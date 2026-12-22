"""Дневной fair-use лимит запросов без корпоративного Atomno API-ключа.

По умолчанию лимита нет (`DEFAULT_BYOK_DAILY_LIMIT = 0`): open-клиент
работает без ограничений по числу запросов. Оператор может включить
fair-use лимит сам — переменной `MCP_ZAKUPKI_BYOK_DAILY_LIMIT` (например,
`10`).

Счётчик ведётся только по успешным сетевым вызовам: неудачные запросы
лимит не расходуют.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from .cache import CacheStore
from .errors import RateLimitedError

#: 0 — запросы без ключа Atomno не ограничены.
DEFAULT_BYOK_DAILY_LIMIT = 0


async def enforce_byok_daily_limit(
    cache: CacheStore,
    *,
    limit: int = DEFAULT_BYOK_DAILY_LIMIT,
    has_atomno_key: bool,
) -> None:
    """Проверить дневной лимит. Ничего не считает — только проверяет.

    С Atomno API-ключом лимит не применяется (hosted billing на сервере).
    При `limit <= 0` запросы не ограничены.
    """
    if has_atomno_key or limit <= 0:
        return
    today = date.today().isoformat()
    count = await cache.get_byok_daily_count(today)
    if count >= limit:
        raise RateLimitedError(
            (
                f"Дневной лимит запросов без Atomno API-ключа исчерпан "
                f"({limit} запросов/сутки). "
                "Получите ключ на https://atomno-mcp.ru/pricing или завтра."
            ),
            details={
                "limit": limit,
                "used": count,
                "date": today,
                "hint": "MCP_ZAKUPKI_ATOMNO_API_KEY снимает лимит (hosted API).",
            },
        )


async def record_byok_usage(
    cache: CacheStore,
    *,
    has_atomno_key: bool,
    limit: int = DEFAULT_BYOK_DAILY_LIMIT,
) -> None:
    """Отметить успешный сетевой вызов (счётчик дневного лимита)."""
    if has_atomno_key or limit <= 0:
        return
    await cache.increment_byok_daily_count(date.today().isoformat())


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()
