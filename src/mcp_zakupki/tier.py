"""Проверки open-core tier (hosted vs BYOK vs Pro-only tools)."""

from __future__ import annotations

from .byok_limit import DEFAULT_BYOK_DAILY_LIMIT, enforce_byok_daily_limit
from .context import ServiceContext
from .errors import ProRequiredError

_ANALYTICS_HINT = (
    "Аналитика заказчиков/поставщиков доступна только через hosted API Atomno. "
    "Получите MCP_ZAKUPKI_ATOMNO_API_KEY: https://atomno-mcp.ru/pricing — "
    "или напишите support@atomno-mcp.ru."
)


def require_atomno_key_for_analytics(ctx: ServiceContext) -> None:
    if not ctx.config.hosted_mode_enabled:
        raise ProRequiredError(
            _ANALYTICS_HINT,
            details={"tools": ["get_customer_history", "get_supplier_stats"]},
        )


async def enforce_byok_if_needed(ctx: ServiceContext) -> None:
    """Дневной лимит запросов без Atomno-ключа.

    По умолчанию лимита нет (`byok_daily_limit = 0`) — проверка ничего не
    блокирует. Лимит включается оператором через
    `MCP_ZAKUPKI_BYOK_DAILY_LIMIT`.
    """
    if ctx.config.hosted_mode_enabled:
        return
    limit = ctx.config.byok_daily_limit
    if limit <= 0:
        limit = DEFAULT_BYOK_DAILY_LIMIT
    if limit <= 0:
        return
    await enforce_byok_daily_limit(
        ctx.cache,
        limit=limit,
        has_atomno_key=ctx.config.hosted_mode_enabled,
    )
