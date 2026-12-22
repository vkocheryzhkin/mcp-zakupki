"""Tool `search_documents` — поиск документов ЕИС по подсистеме.

Термины ЕИС, а не свои: документ лежит в подсистеме (ПРИЗ, РИ223, РГК,
РД223) и имеет тип из справочника `nsiDocumentTypes`. Отбор — теми же
операциями, что и в схеме сервиса отдачи документов:

* `getDocsByOrgRegion` — по региону заказчика и дате размещения;
* `getDocsByReestrNumber` — по реестровому номеру (регион не нужен).
"""

from __future__ import annotations

import time

from ..cache import make_args_hash
from ..context import ServiceContext
from ..errors import McpZakupkiError, ValidationError
from ..providers.eis_official.subsystems import SUBSYSTEMS
from ..schemas import ContractStatus, DocumentCard, DocumentSearchFilter, LawType
from ..validators import validate_inn, validate_ogrn

_TOOL_NAME = "search_documents"


async def search_documents(
    ctx: ServiceContext,
    *,
    subsystem: str | None = None,
    document_type: str | None = None,
    query: str | None = None,
    customer_inn: str | None = None,
    customer_ogrn: str | None = None,
    reg_number: str | None = None,
    region: str | None = None,
    price_min_rub: float | None = None,
    price_max_rub: float | None = None,
    status: list[str] | None = None,
    publish_date_from: str | None = None,
    publish_date_to: str | None = None,
    law_type: list[str] | None = None,
    limit: int = 20,
    page: int = 1,
    provider: str | None = None,
) -> list[DocumentCard]:
    """Найти документы ЕИС по подсистеме и параметрам отбора."""
    started = time.perf_counter()
    if subsystem is not None and subsystem not in SUBSYSTEMS:
        raise ValidationError(
            f"Неизвестная подсистема ЕИС {subsystem!r}. Доступны: "
            f"{', '.join(SUBSYSTEMS)}.",
            details={"field": "subsystem", "value": subsystem},
        )
    if not (query or customer_inn or customer_ogrn or reg_number or region):
        raise ValidationError(
            "search_documents: укажите хотя бы один параметр отбора — текст, "
            "ИНН, ОГРН, реестровый номер или регион.",
            details={"field": "query"},
        )
    if price_min_rub is not None and price_max_rub is not None:
        if price_min_rub > price_max_rub:
            raise ValidationError(
                "search_documents: нижняя граница цены больше верхней.",
                details={"price_min_rub": price_min_rub, "price_max_rub": price_max_rub},
            )
    inn_n = validate_inn(customer_inn)
    ogrn_n = validate_ogrn(customer_ogrn)
    laws = _coerce_laws(law_type)
    statuses = _coerce_statuses(status)
    region_n = region.strip().zfill(2) if region and region.strip().isdigit() else None
    if region is not None and region_n is None:
        raise ValidationError(
            f"Код региона должен быть числом: {region!r}.",
            details={"field": "region", "value": region},
        )

    filter_ = DocumentSearchFilter(
        subsystem=subsystem,
        document_type=document_type,
        law_type=laws,
        reg_number=reg_number,
        query=query,
        customer_inn=inn_n,
        customer_ogrn=ogrn_n,
        region=region_n,
        price_min_rub=price_min_rub,
        price_max_rub=price_max_rub,
        status=statuses,
        publish_date_from=publish_date_from,
        publish_date_to=publish_date_to,
        limit=limit,
        page=page,
    )
    args_hash = make_args_hash(
        {
            "subsystem": subsystem,
            "document_type": document_type,
            "law_type": [law.value for law in laws],
            "reg_number": reg_number,
            "query": query,
            "inn": inn_n,
            "ogrn": ogrn_n,
            "region": region_n,
            "price": [price_min_rub, price_max_rub],
            "status": [s.value for s in statuses],
            "publish_date": [publish_date_from, publish_date_to],
            "limit": limit,
            "page": page,
            "provider": provider,
        }
    )

    try:
        if ctx.config.hosted_mode_enabled:
            raise ValidationError(
                "Поиск документов ЕИС в hosted-режиме не поддерживается: "
                "используйте прямой источник.",
                details={"field": "provider"},
            )
        cards = await ctx.resolver.search_documents(filter_, provider_name=provider)
    except McpZakupkiError as exc:
        await ctx.cache.write_audit(
            _TOOL_NAME,
            args_hash,
            provider=None,
            cache_hit=False,
            status="error",
            latency_ms=int((time.perf_counter() - started) * 1000),
            error_class=type(exc).__name__,
        )
        raise
    await ctx.cache.write_audit(
        _TOOL_NAME,
        args_hash,
        provider=cards[0].source_provider if cards else None,
        cache_hit=False,
        status="ok",
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
    return cards


def _coerce_laws(values: list[str] | None) -> list[LawType]:
    """Законы для поиска документов.

    Подсистемы ЕИС (ПРИЗ, РИ223, РГК, РД223) ведутся по 44-ФЗ и 223-ФЗ;
    615-ПП в них не представлено.
    """
    if not values:
        return []
    out: list[LawType] = []
    for value in values:
        try:
            law = LawType(value)
        except ValueError as exc:
            raise ValidationError(
                "Допустимые законы: 44-fz, 223-fz.",
                details={"field": "law_type", "values": values},
            ) from exc
        if law not in (LawType.FZ_44, LawType.FZ_223):
            raise ValidationError(
                "Документы ЕИС ведутся по 44-ФЗ и 223-ФЗ: допустимые законы — "
                "44-fz, 223-fz.",
                details={"field": "law_type", "values": values},
            )
        out.append(law)
    return out


def _coerce_statuses(values: list[str] | None) -> list[ContractStatus]:
    """Статусы исполнения контракта."""
    if not values:
        return []
    out: list[ContractStatus] = []
    for value in values:
        try:
            out.append(ContractStatus(value))
        except ValueError as exc:
            allowed = ", ".join(status.value for status in ContractStatus)
            raise ValidationError(
                f"Неизвестный статус контракта {value!r}. Допустимые: {allowed}.",
                details={"field": "status", "value": value, "values": allowed},
            ) from exc
    return out


__all__ = ["search_documents"]
