"""Tool `get_document` — карточка одного документа ЕИС по реестровому номеру.

Реестровый номер — термин ЕИС: он однозначно идентифицирует документ в
подсистеме (извещение, протокол, контракт, договор закупки).
"""

from __future__ import annotations

import time

from ..cache import make_args_hash
from ..context import ServiceContext
from ..errors import McpZakupkiError, ValidationError
from ..providers.eis_official.subsystems import SUBSYSTEMS
from ..schemas import DocumentCard

_TOOL_NAME = "get_document"


async def get_document(
    ctx: ServiceContext,
    *,
    reg_number: str,
    subsystem: str | None = None,
    document_type: str | None = None,
    provider: str | None = None,
) -> DocumentCard:
    """Получить карточку документа ЕИС по реестровому номеру."""
    started = time.perf_counter()
    number = (reg_number or "").strip()
    if not number:
        raise ValidationError(
            "get_document: нужен реестровый номер документа.",
            details={"field": "reg_number"},
        )
    if subsystem is not None and subsystem not in SUBSYSTEMS:
        raise ValidationError(
            f"Неизвестная подсистема ЕИС {subsystem!r}. Доступны: "
            f"{', '.join(SUBSYSTEMS)}.",
            details={"field": "subsystem", "value": subsystem},
        )
    args_hash = make_args_hash(
        {
            "reg_number": number,
            "subsystem": subsystem,
            "document_type": document_type,
            "provider": provider,
        }
    )

    try:
        if ctx.config.hosted_mode_enabled:
            raise ValidationError(
                "Получение документов ЕИС в hosted-режиме не поддерживается: "
                "используйте прямой источник.",
                details={"field": "provider"},
            )
        card = await ctx.resolver.get_document(
            number,
            subsystem=subsystem,
            document_type=document_type,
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
        provider=card.source_provider,
        cache_hit=False,
        status="ok",
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
    return card


__all__ = ["get_document"]
