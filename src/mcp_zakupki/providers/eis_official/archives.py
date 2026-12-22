"""Скачивание и распаковка архивов ХД, которые отдаёт сервис ЕИС.

Сервис отдачи документов возвращает не сами документы, а ссылки на архивы
(`archiveUrl`) в хранилище документов ЕИС. Архив — zip с XML-документами
ТФФ и подписями.

Скачивание идёт по тому же защищённому каналу, что и SOAP: с сертификатом
внешней системы, если он задан.
"""

from __future__ import annotations

import asyncio
import io
import logging
import zipfile
from typing import Any
from urllib.parse import urlsplit

import httpx

from ...errors import NotFoundError, ParseError, ProviderUnavailableError

logger = logging.getLogger(__name__)

#: Максимальный размер архива, байт. Защита от «zip-бомбы».
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
#: Максимальное число файлов в архиве.
MAX_ARCHIVE_MEMBERS = 5000
#: Сколько раз повторять скачивание, если архив ещё не собран на стороне
#: ЕИС (HTTP 404). Хранилище отдаёт ссылку до того, как «compound» собран,
#: поэтому первый запрос может 404-ить, а следующий — отдать архив.
ARCHIVE_RETRIES = 3
#: Пауза между попытками, секунд.
ARCHIVE_RETRY_DELAY = 1.5


def _ssl_context(config) -> Any:
    from ...ru_ca import ssl_context_with_mintcifry

    ctx = ssl_context_with_mintcifry()
    cert = config.providers.eis_cert
    if cert:
        key = config.providers.eis_cert_key
        password = config.providers.eis_cert_password
        if key:
            ctx.load_cert_chain(certfile=cert, keyfile=key, password=password)
        else:
            ctx.load_cert_chain(certfile=cert, password=password)
    return ctx


def _client_cert(config) -> Any:
    cert = config.providers.eis_cert
    if not cert:
        return None
    key = config.providers.eis_cert_key
    password = config.providers.eis_cert_password
    return (cert, key) if key else (cert, password)


def rewrite_to_proxy(url: str, proxy: str | None) -> str:
    """Перенести адрес архива на локальный TLS-прокси.

    ЕИС отдаёт ссылки вида `https://int44.zakupki.gov.ru/dstore/…`.
    Через stunnel (КриптоПро CSP) их нужно качать по тому же локальному
    адресу: путь сохраняется, схема и хост заменяются на прокси.
    """
    if not proxy:
        return url
    parts = urlsplit(url)
    proxy_parts = urlsplit(proxy)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return f"{proxy_parts.scheme}://{proxy_parts.netloc}{path}"


async def download_archive(
    config,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    client: httpx.AsyncClient | None = None,
) -> bytes:
    """Скачать архив ЕИС по ссылке `archiveUrl`.

    В канале токена ЕИС ждёт токен в HTTP-заголовке `individualPerson_token`.

    Ссылка ведёт на «compound» — архив, который ЕИС собирает асинхронно, и
    хранилище отдаёт ссылку до того, как сборка закончилась. Поэтому HTTP 404
    означает «ещё не готово», а не «нет такого»: запрос повторяется.
    """
    target = rewrite_to_proxy(url, config.providers.eis_proxy)
    proxy = config.providers.eis_proxy
    request_headers = {"User-Agent": config.user_agent, **(headers or {})}
    owns = client is None
    if owns:
        client = httpx.AsyncClient(
            timeout=config.http_timeout_s,
            verify=_ssl_context(config) if not proxy else True,
            cert=_client_cert(config) if not proxy else None,
            follow_redirects=True,
            headers=request_headers,
        )
    try:
        response = None
        for attempt in range(1, ARCHIVE_RETRIES + 1):
            try:
                response = await client.get(target)
            except httpx.HTTPError as exc:
                if attempt == ARCHIVE_RETRIES:
                    raise ProviderUnavailableError(
                        f"Не удалось скачать архив ЕИС: {exc}",
                        details={"provider": "eis_official", "url": target},
                    ) from exc
                logger.info(
                    "Архив ЕИС недоступен (попытка %s/%s): %s — повторяем",
                    attempt,
                    ARCHIVE_RETRIES,
                    exc,
                )
                await asyncio.sleep(ARCHIVE_RETRY_DELAY)
                continue
            if response.status_code != 404:
                break
            if attempt == ARCHIVE_RETRIES:
                break
            logger.info(
                "Архив ЕИС ещё не собран (HTTP 404, попытка %s/%s) — повторяем",
                attempt,
                ARCHIVE_RETRIES,
            )
            await asyncio.sleep(ARCHIVE_RETRY_DELAY)
        assert response is not None
    finally:
        if owns:
            await client.aclose()
    if response.status_code == 404:
        raise NotFoundError(
            "ЕИС вернула ссылку на архив, но сам архив не отдался даже с "
            "повторами — вероятно, документ ещё не опубликован в хранилище.",
            details={"provider": "eis_official", "url": target},
        )
    if response.status_code >= 400:
        raise ProviderUnavailableError(
            f"ЕИС вернула HTTP {response.status_code} при скачивании архива.",
            details={"provider": "eis_official", "url": target, "status": response.status_code},
        )
    if len(response.content) > MAX_ARCHIVE_BYTES:
        raise ParseError(
            "Архив ЕИС превышает допустимый размер.",
            details={"provider": "eis_official", "size": len(response.content)},
        )
    return response.content


def extract_xml_members(payload: bytes) -> dict[str, bytes]:
    """Достать из zip-архива XML-документы: ``{имя файла: содержимое}``."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise ParseError(
            "Ответ ЕИС не является zip-архивом.",
            details={"provider": "eis_official"},
        ) from exc
    members = archive.namelist()
    if len(members) > MAX_ARCHIVE_MEMBERS:
        raise ParseError(
            "В архиве ЕИС слишком много файлов.",
            details={"provider": "eis_official", "members": len(members)},
        )
    out: dict[str, bytes] = {}
    for info in archive.infolist():
        if info.is_dir():
            continue
        name = info.filename
        if not name.lower().endswith(".xml"):
            continue
        if info.file_size > MAX_ARCHIVE_BYTES:
            continue
        try:
            out[name] = archive.read(name)
        except (RuntimeError, zipfile.BadZipFile) as exc:  # pragma: no cover
            logger.warning("Не удалось прочитать %s из архива ЕИС: %s", name, exc)
    return out


__all__ = ["MAX_ARCHIVE_BYTES", "download_archive", "extract_xml_members"]
