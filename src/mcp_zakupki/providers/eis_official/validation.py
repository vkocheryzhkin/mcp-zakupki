"""Сборка и проверка SOAP-запросов по официальным схемам ЕИС.

Запросы строятся в `requests.py` как обычные словари, но ЕИС принимает их
строго по XSD. Модуль умеет сериализовать запрос в XML тем же движком, что
используется для отправки (zeep), и проверить его по приложенной схеме
`getDocsMIS-ws-api.xsd`.

Это даёт проверку без сети: если схемы обновились и набор полей изменился,
проверка падает на тестах, а не на боевом вызове.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from ...errors import ParseError, ValidationError

logger = logging.getLogger(__name__)


@lru_cache(maxsize=2)
def _zeep_client(channel: str = "token"):
    """zeep-клиент по локальному WSDL (без обращения к сети)."""
    from ...config import AppConfig
    from .soap import EisSoapClient, _default_wsdl_path

    config = AppConfig.from_env({})
    client = EisSoapClient(config, wsdl_path=_default_wsdl_path(channel))
    return client.client


@lru_cache(maxsize=2)
def _xsd_schema(channel: str = "token"):
    """Схема запросов сервиса отдачи документов из приложенных файлов."""
    from lxml import etree

    from . import versions

    rel = (
        "fz44/GetDocsWS/GetDocsIndividualPerson/getDocsIP-ws-api.xsd"
        if channel == "token"
        else "fz44/GetDocsWS/GetDocsMIS/getDocsMIS-ws-api.xsd"
    )
    path = str(versions.vendored_path(rel))
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    doc = etree.parse(path, parser)
    return etree.XMLSchema(doc)


def serialize_request(
    operation: str,
    request: dict[str, Any],
    *,
    channel: str = "token",
) -> Any:
    """Сериализовать запрос в SOAP-конверт (lxml-элемент) — тем же кодом, что шлёт zeep."""
    client = _zeep_client(channel)
    try:
        op = client._default_service._binding._operations[operation]  # noqa: SLF001
    except KeyError as exc:
        raise ValidationError(
            f"Сервис ЕИС не знает операцию {operation!r}.",
            details={"provider": "eis_official", "operation": operation},
        ) from exc
    try:
        serialized = op.create(**request)
    except TypeError as exc:
        raise ValidationError(
            f"Поля запроса {operation!r} не совпадают со схемой ЕИС: {exc}",
            details={"provider": "eis_official", "operation": operation},
        ) from exc
    return serialized.content


def request_body(content: Any) -> Any:
    """Достать корневой элемент тела запроса из SOAP-конверта."""
    if isinstance(content, (bytes, str)):
        from lxml import etree

        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        content = etree.fromstring(content.encode("utf-8") if isinstance(content, str) else content, parser)
    body = content.find("{http://schemas.xmlsoap.org/soap/envelope/}Body")
    if body is None or len(body) == 0:
        raise ParseError(
            "В SOAP-конверте ЕИС нет тела запроса.",
            details={"provider": "eis_official"},
        )
    return body[0]


def validate_request(
    operation: str,
    request: dict[str, Any],
    *,
    channel: str = "token",
) -> bytes:
    """Собрать запрос и проверить его по схеме ЕИС. Возвращает XML тела."""
    from lxml import etree

    content = serialize_request(operation, request, channel=channel)
    element = request_body(content)
    schema = _xsd_schema(channel)
    if not schema.validate(element):
        errors = "; ".join(str(e) for e in schema.error_log)
        raise ValidationError(
            f"Запрос {operation!r} не соответствует схеме ЕИС: {errors}",
            details={"provider": "eis_official", "operation": operation},
        )
    return etree.tostring(element, encoding="unicode").encode("utf-8")


__all__ = ["request_body", "serialize_request", "validate_request"]
