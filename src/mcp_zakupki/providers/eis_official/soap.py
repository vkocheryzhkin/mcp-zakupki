"""SOAP-клиент интеграции ЕИС (сервис отдачи документов GetDocsMIS).

Транспорт — HTTPS с двусторонней аутентификацией по сертификату
внешней системы (п. 2.19 Альбома ТФФ ЕИС). Код системы отправителя
(`index/sender`) сверяется ЕИС с данными сертификата, а токены
организаций передаются в SOAP-заголовке `organizationTokens`.

Схемы берутся из локального пакета (`data/fz44/...`), поэтому клиент
не тянет WSDL из сети и работает офлайн при построении.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import ssl
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ...errors import (
    AuthFailedError,
    ConfigurationError,
    NotFoundError,
    ParseError,
    ProviderUnavailableError,
)
from . import versions
from .cert import inspect_certificate, load_client_cert

logger = logging.getLogger(__name__)

#: Таймаут SOAP-вызова, секунд.
DEFAULT_SOAP_TIMEOUT = 120.0


class ZeepNotInstalledError(RuntimeError):
    """Экстра `eis-official` (zeep) не установлена."""


def _require_zeep():
    try:
        import zeep  # noqa: F401
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise ZeepNotInstalledError(
            "Провайдер eis_official требует extras: "
            'pip install "atomno-mcp-zakupki[eis-official]"'
        ) from exc
    return zeep


def _ssl_context(config) -> ssl.SSLContext:
    """Контекст TLS: корни Минцифры + клиентский сертификат.

    С 13.03.2026 ЕИС принимает корни сама, а цепочку
    «клиентский → промежуточный → корневой» строит и передаёт клиент
    (п. 2.19 Альбома ТФФ). Поэтому в PEM-файле сертификата должен быть
    и промежуточный сертификат; в PKCS#12 цепочка лежит внутри контейнера.
    """
    from ...ru_ca import ssl_context_with_mintcifry

    ctx = ssl_context_with_mintcifry()
    cert = config.providers.eis_cert
    if cert:
        load_client_cert(
            ctx,
            cert,
            config.providers.eis_cert_key,
            config.providers.eis_cert_password,
        )
    return ctx


def _ssl_adapter(ssl_context: ssl.SSLContext):
    """HTTPAdapter с собственным SSL-контекстом.

    `requests` не принимает `SSLContext` в `session.verify` — контекст
    (корни Минцифры + клиентский сертификат) подключается через пул
    соединений адаптера. `requests` — зависимость zeep (экстра
    `eis-official`), поэтому импортируется лениво.
    """
    import requests

    class _SSLContextAdapter(requests.adapters.HTTPAdapter):
        def __init__(self, ctx: ssl.SSLContext, **kwargs) -> None:
            self._ssl_context = ctx
            super().__init__(**kwargs)

        def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
            pool_kwargs["ssl_context"] = self._ssl_context
            return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)

    return _SSLContextAdapter(ssl_context)


class EisSoapClient:
    """Обёртка над zeep-клиентом сервиса отдачи документов ЕИС.

    Два канала:

    * ``token`` — сервис отдачи для физлиц и ИП (``getDocsIP``). Доступ по
      текстовому токену в SOAP-заголовке ``individualPerson_token``;
      сертификат не нужен.
    * ``system`` — сервис отдачи для интеграторов (``getDocsMIS``). Доступ по
      клиентскому сертификату и коду системы отправителя.
    """

    def __init__(
        self,
        config,
        *,
        wsdl_path: Path | None = None,
        endpoint: str | None = None,
    ) -> None:
        self._config = config
        self._client = None
        self._channel = config.providers.eis_channel or "token"
        self._wsdl_path = wsdl_path or _default_wsdl_path(self._channel)
        self._proxy = config.providers.eis_proxy
        self._endpoint = endpoint or self._service_endpoint()

    # ---- адреса --------------------------------------------------------
    @property
    def channel(self) -> str:
        """`token` (getDocsIP) или `system` (getDocsMIS)."""
        return self._channel

    @property
    def config(self):
        """Конфигурация приложения (нужна для скачивания архивов)."""
        return self._config

    @property
    def uses_token(self) -> bool:
        """Доступ по текстовому токену, без сертификата."""
        return self._channel == "token"

    def _service_endpoint(self) -> str:
        """Адрес сервиса: напрямую в ЕИС или через локальный TLS-прокси.

        Через прокси (stunnel из КриптоПро CSP) путь сервиса сохраняется —
        прокси пересылает его удалённому хосту как есть.
        """
        providers = self._config.providers
        service = providers.eis_ip_url if self.uses_token else providers.eis_mis_url
        if not self._proxy:
            return service
        path = urlsplit(service).path
        return self._proxy.rstrip("/") + path

    @property
    def uses_proxy(self) -> bool:
        """TLS и клиентский сертификат берёт на себя локальный прокси."""
        return bool(self._proxy)

    # ---- построение клиента -------------------------------------------
    def _build(self):
        zeep = _require_zeep()
        import requests
        from zeep.transports import Transport

        session = requests.Session()
        # Корни Минцифры нужны в обоих каналах: сертификат самого ЕИС
        # выдан российским УЦ и не входит в стандартный набор certifi.
        # `requests` не умеет `verify=SSLContext` — контекст подключаем
        # через собственный HTTPAdapter.
        session.mount("https://", _ssl_adapter(_ssl_context(self._config)))
        if self.uses_token:
            # Канал физлица/ИП: сертификат не нужен, доступ — по токену
            # в SOAP-заголовке individualPerson_token.
            logger.info("SOAP ЕИС: канал token (getDocsIP), токен в заголовке")
        elif self.uses_proxy:
            # TLS и сертификат предъявляет локальный прокси (stunnel +
            # КриптоПро CSP) — клиент говорит с ним обычным HTTP.
            logger.info("SOAP ЕИС: работаем через локальный прокси %s", self._proxy)
        else:
            cert = self._config.providers.eis_cert
            if cert:
                key = self._config.providers.eis_cert_key
                password = self._config.providers.eis_cert_password
                session.cert = (cert, key) if key else (cert, password)
        transport = Transport(
            session=session,
            timeout=self._config.http_timeout_s or DEFAULT_SOAP_TIMEOUT,
        )
        client = zeep.Client(str(self._wsdl_path), transport=transport)
        # ServiceProxy создаётся лениво — сначала он, потом адрес.
        service = client.service
        if self._endpoint:
            # Адрес сервиса в WSDL — константа ЕИС; фронтальные домены
            # меняются (п. 2.18 Альбома ТФФ), поэтому адрес переопределяем.
            self._override_address(service, self._endpoint)
        self._client = client
        self._service = service
        return client

    @staticmethod
    def _override_address(service, endpoint: str) -> None:
        """Подменить адрес сервиса: binding_options читаются при каждом вызове."""
        options = getattr(service, "_binding_options", None)
        if isinstance(options, dict) and "address" in options:
            options["address"] = endpoint
            return
        logger.warning("Не удалось переопределить адрес SOAP-сервиса ЕИС")

    @property
    def client(self):
        if self._client is None:
            self._build()
        return self._client

    @property
    def service(self):
        self.client  # noqa: B018 — ленивая инициализация
        return self._service

    # ---- вызовы --------------------------------------------------------
    def preflight(self) -> None:
        """Проверить канал до сетевого вызова.

        Без этого ЕИС просто разрывает соединение, и непонятно, что
        не так: сертификат не тот, ключа нет или цепочка не собрана.
        """
        if self.uses_token:
            # Сертификат не нужен — нужен только токен.
            if not self._config.providers.eis_token:
                raise ConfigurationError(
                    "Каналу token нужен MCP_ZAKUPKI_EIS_TOKEN — текстовый токен "
                    "сервисов отдачи информации ЕИС (личный кабинет).",
                    details={"provider": "eis_official", "channel": self._channel},
                )
            return
        if self.uses_proxy:
            self._preflight_proxy()
            return
        providers = self._config.providers
        report = inspect_certificate(
            providers.eis_cert,
            key_path=providers.eis_cert_key,
            password=providers.eis_cert_password,
        )
        if report.ok:
            return
        problems = "; ".join(report.problems) or report.error or "неизвестная причина"
        raise ConfigurationError(
            f"Клиентский сертификат ЕИС непригоден: {problems}",
            details={
                "provider": "eis_official",
                "cert": report.path,
                "format": report.fmt,
                "algorithm": report.algorithm,
                "issuer": report.issuer,
                "problems": report.problems,
            },
        )

    def _preflight_proxy(self) -> None:
        """Проверить, что локальный TLS-прокси слушает и отвечает."""
        parts = urlsplit(self._proxy or "")
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if not host:
            raise ConfigurationError(
                "MCP_ZAKUPKI_EIS_PROXY задан некорректно: не указан хост.",
                details={"provider": "eis_official", "proxy": self._proxy},
            )
        try:
            with socket.create_connection((host, port), timeout=5):
                pass
        except OSError as exc:
            raise ConfigurationError(
                f"Локальный TLS-прокси ЕИС недоступен на {host}:{port} — {exc}. "
                "Проверьте, что запущен stunnel из КриптоПро CSP "
                "(cprocsp-stunnel) с настроенным сертификатом.",
                details={"provider": "eis_official", "proxy": self._proxy, "error": str(exc)},
            ) from exc

    def call_sync(self, operation: str, request: Any) -> Any:
        """Синхронный SOAP-вызов: имя операции + тело запроса (dict).."""
        self.preflight()
        client = self.client
        proxy = getattr(client.service, operation)
        headers = self._soap_headers()
        try:
            return proxy(_soapheaders=headers, **request)
        except Exception as exc:  # noqa: BLE001 — приводим к типовым ошибкам
            raise _map_exception(exc, operation) from exc

    async def call(self, operation: str, request: Any) -> Any:
        """Асинхронная обёртка: zeep синхронный, выполняем в потоке."""
        return await asyncio.to_thread(self.call_sync, operation, request)

    def _soap_headers(self) -> list[Any]:
        """SOAP-заголовки запроса.

        Канал токена: `individualPerson_token` — идентификатор организации,
        выданный в личном кабинете ЕИС (п. 2.9.17 Альбома ТФФ). Элемент
        без пространства имён — так его отдаёт сервис отдачи для физлиц.
        """
        headers: list[Any] = []
        token = self._config.providers.eis_token
        if self.uses_token:
            if not token:
                raise AuthFailedError(
                    "Не задан MCP_ZAKUPKI_EIS_TOKEN — канал token требует токен "
                    "сервисов отдачи информации ЕИС (личный кабинет).",
                    details={"provider": "eis_official", "channel": self._channel},
                )
            from lxml import etree

            header = etree.Element("individualPerson_token")
            header.text = token
            headers.append(header)
        else:
            # Канал интегратора: токены организаций в заголовке organizationTokens.
            if token:
                from lxml import etree

                header = etree.Element("organizationTokens")
                header.text = token
                headers.append(header)
        return headers

    def archive_headers(self) -> dict[str, str]:
        """Заголовки скачивания архива ХД (токен передаётся в заголовке)."""
        headers: dict[str, str] = {}
        token = self._config.providers.eis_token
        if token and self.uses_token:
            headers["individualPerson_token"] = token
        return headers

    def close(self) -> None:
        self._client = None
        self._service = None


def _default_wsdl_path(channel: str = "token") -> Path:
    """Путь к приложенному WSDL сервиса отдачи документов.

    zeep разрешает относительные `schemaLocation` по файловой системе,
    поэтому схемы должны лежать рядом с WSDL на диске.
    """
    if channel == "token":
        rel = "fz44/GetDocsWS/GetDocsIndividualPerson/WSDL/WebServiceGetDocsIP.wsdl"
    else:
        rel = "fz44/GetDocsWS/GetDocsMIS/WSDL/WebServiceGetDocsMis.wsdl"
    path = Path(str(versions.vendored_path(rel)))
    if not path.is_file():
        raise ProviderUnavailableError(
            f"Схемы ЕИС недоступны на диске: нет файла {rel}. "
            "Установите пакет обычным pip (wheel распаковывается) — "
            "путь к схемам: src/mcp_zakupki/providers/eis_official/data.",
            details={"provider": "eis_official"},
        )
    return path


def _map_exception(exc: Exception, operation: str) -> Exception:
    """Привести ошибку zeep/requests к типовым исключениям проекта."""
    name = type(exc).__name__
    text = str(exc)
    if name == "Fault":
        code = ""
        message = text
        fault = getattr(exc, "message", None)
        if fault is not None:
            message = str(fault)
        detail = getattr(exc, "detail", None)
        if detail is not None:
            text_detail = getattr(detail, "text", None)
            if text_detail:
                code = str(text_detail)
        if "13" in code or "not authorized" in message.lower():
            return AuthFailedError(
                f"ЕИС отклонила запрос {operation}: нет прав на получение документов "
                f"или сертификат не зарегистрирован.",
                details={"provider": "eis_official", "operation": operation, "code": code},
            )
        return ProviderUnavailableError(
            f"ЕИС вернула ошибку на вызов {operation}: {message}",
            details={"provider": "eis_official", "operation": operation, "code": code},
        )
    if name in {"SSLError", "SSLEOFError"} or "certificate verify failed" in text.lower():
        return AuthFailedError(
            "TLS-сертификат внешней системы отклонён ЕИС "
            "(проверьте сертификат Минфина и цепочку доверия).",
            details={"provider": "eis_official", "operation": operation},
        )
    if name in {"ConnectionError", "ConnectTimeout", "ReadTimeout", "Timeout"}:
        return ProviderUnavailableError(
            f"Нет связи с сервисом ЕИС при вызове {operation}: {text}",
            details={"provider": "eis_official", "operation": operation},
        )
    if name in {"ValidationError", "XMLSyntaxError"}:
        return ParseError(
            f"Ответ ЕИС не соответствует схеме при вызове {operation}: {text}",
            details={"provider": "eis_official", "operation": operation},
        )
    if isinstance(exc, NotFoundError):
        return exc
    return ProviderUnavailableError(
        f"Сбой SOAP-вызова {operation}: {text}",
        details={"provider": "eis_official", "operation": operation, "error": name},
    )


def cert_is_configured(config) -> bool:
    """Задан ли клиентский сертификат."""
    return bool(config.providers.eis_cert)


def default_cert_paths() -> dict[str, str]:
    """Подсказка по умолчанию для путей сертификата (для ошибок конфигурации)."""
    base = os.environ.get("MCP_ZAKUPKI_EIS_CERT_DIR", "")
    return {
        "cert": os.path.join(base, "cert.pem") if base else "",
        "key": os.path.join(base, "key.pem") if base else "",
    }


__all__ = ["EisSoapClient", "ZeepNotInstalledError", "cert_is_configured"]
