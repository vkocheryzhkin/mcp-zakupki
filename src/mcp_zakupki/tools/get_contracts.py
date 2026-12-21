"""Tool `get_contracts` — поиск контрактов и договоров закупки в ЕИС.

Контракты (44-ФЗ) и договоры закупки (223-ФЗ) ведутся в отдельных
реестрах ЕИС, поэтому это не извещения и не карточка закупки:

* 44-ФЗ — `zakupki.gov.ru/epz/contract/search/results.html`;
* 223-ФЗ — `zakupki.gov.ru/epz/contractfz223/search/results.html`.
"""

from __future__ import annotations

import time

from ..cache import make_args_hash
from ..context import ServiceContext
from ..errors import McpZakupkiError, ValidationError
from ..schemas import ContractCard, LawType
from ..validators import validate_inn, validate_ogrn

_TOOL_NAME = "get_contracts"


async def get_contracts(
    ctx: ServiceContext,
    *,
    inn: str | None = None,
    ogrn: str | None = None,
    reg_number: str | None = None,
    law_type: list[str] | None = None,
    limit: int = 20,
    provider: str | None = None,
) -> list[ContractCard]:
    """Найти контракты и договоры закупки в реестрах ЕИС."""
    started = time.perf_counter()
    inn_n = validate_inn(inn)
    ogrn_n = validate_ogrn(ogrn)
    if not (inn_n or ogrn_n or reg_number):
        raise ValidationError(
            "get_contracts: укажите ИНН, ОГРН или реестровый номер контракта.",
            details={"inn": inn, "ogrn": ogrn, "reg_number": reg_number},
        )
    laws = _coerce_laws(law_type)
    args_hash = make_args_hash(
        {
            "inn": inn_n,
            "ogrn": ogrn_n,
            "reg_number": reg_number,
            "law_type": [law.value for law in laws],
            "limit": limit,
            "provider": provider,
        }
    )

    try:
        if ctx.config.hosted_mode_enabled:
            raise ValidationError(
                "Поиск контрактов в hosted-режиме не поддерживается: "
                "используйте прямой источник.",
                details={"field": "provider"},
            )
        cards = await ctx.resolver.search_contracts(
            inn=inn_n,
            ogrn=ogrn_n,
            reg_number=reg_number,
            law_type=laws,
            limit=limit,
            provider_name=provider,
        )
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
    """Законы для поиска контрактов: 44-ФЗ и 223-ФЗ."""
    if not values:
        return [LawType.FZ_44, LawType.FZ_223]
    out: list[LawType] = []
    for value in values:
        try:
            law = LawType(value)
        except ValueError as exc:
            raise ValidationError(
                "Для контрактов допустимы законы: 44-fz, 223-fz.",
                details={"field": "law_type", "values": values},
            ) from exc
        if law not in (LawType.FZ_44, LawType.FZ_223):
            raise ValidationError(
                "Для контрактов допустимы законы: 44-fz, 223-fz.",
                details={"field": "law_type", "values": values},
            )
        out.append(law)
    return out


__all__ = ["get_contracts"]
