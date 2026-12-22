"""Дневной лимит запросов без ключа Atomno: по умолчанию лимита нет."""

from __future__ import annotations

import pytest
import respx

from mcp_zakupki.config import AppConfig
from mcp_zakupki.context import ServiceContext
from mcp_zakupki.errors import McpZakupkiError, RateLimitedError
from mcp_zakupki.tools.get_tender import get_tender


def _cfg(tmp_path, **env) -> AppConfig:
    base = {
        "MCP_ZAKUPKI_CACHE_DB": str(tmp_path / "limit.sqlite"),
        "MCP_ZAKUPKI_PROVIDERS": "damia",
        "MCP_ZAKUPKI_DAMIA_KEY": "synthetic-key",
    }
    base.update(env)
    return AppConfig.from_env(base)


class TestDefaultIsUnlimited:
    def test_default_limit_is_zero(self) -> None:
        cfg = AppConfig.from_env({})
        assert cfg.byok_daily_limit == 0

    def test_env_can_enable_a_limit(self) -> None:
        cfg = AppConfig.from_env({"MCP_ZAKUPKI_BYOK_DAILY_LIMIT": "25"})
        assert cfg.byok_daily_limit == 25

    async def test_many_calls_are_allowed_without_a_limit(self, tmp_path) -> None:
        config = _cfg(tmp_path)
        with respx.mock as router:
            route = router.get("https://api.damia.ru/zakupki/zakupka").respond(
                200,
                json={
                    "reg": "0358300000826000043",
                    "title": "t",
                    "fz": "44",
                    "price": 1.0,
                },
            )
            async with ServiceContext(config) as ctx:
                # Разные номера — каждый вызов идёт в сеть (мимо кэша).
                for index in range(25):
                    number = f"03583000008260000{index:02d}"
                    tender = await get_tender(ctx, reg_number=number)
                    assert tender.source_provider == "damia"
        assert route.call_count == 25

    async def test_counter_stays_zero_when_unlimited(self, tmp_path) -> None:
        config = _cfg(tmp_path)
        with respx.mock as router:
            router.get("https://api.damia.ru/zakupki/zakupka").respond(
                200, json={"reg": "0358300000826000043", "title": "t", "fz": "44", "price": 1.0}
            )
            async with ServiceContext(config) as ctx:
                await get_tender(ctx, reg_number="0358300000826000043")
                assert await ctx.cache.get_byok_daily_count(
                    __import__("datetime").date.today().isoformat()
                ) == 0


class TestOptInLimit:
    async def test_limit_blocks_after_the_configured_number_of_calls(self, tmp_path) -> None:
        config = _cfg(tmp_path, MCP_ZAKUPKI_BYOK_DAILY_LIMIT="2")
        with respx.mock as router:
            route = router.get("https://api.damia.ru/zakupki/zakupka").respond(
                200, json={"reg": "0358300000826000043", "title": "t", "fz": "44", "price": 1.0}
            )
            async with ServiceContext(config) as ctx:
                # Каждый успешный вызов считается ровно один раз.
                for number in ("0358300000826000043", "0358300000826000044"):
                    await get_tender(ctx, reg_number=number)
                with pytest.raises(RateLimitedError) as failure:
                    await get_tender(ctx, reg_number="0358300000826000045")
        assert route.call_count == 2
        assert failure.value.details["limit"] == 2
        assert failure.value.details["used"] == 2

    async def test_failed_call_does_not_consume_the_limit(self, tmp_path) -> None:
        config = _cfg(tmp_path, MCP_ZAKUPKI_BYOK_DAILY_LIMIT="1")
        with respx.mock as router:
            router.get("https://api.damia.ru/zakupki/zakupka").respond(
                500, json={"error": "boom"}
            )
            async with ServiceContext(config) as ctx:
                with pytest.raises(McpZakupkiError):
                    await get_tender(ctx, reg_number="0358300000826000043")
                # Лимит не израсходован — следующий вызов ещё разрешён.
                router.get("https://api.damia.ru/zakupki/zakupka").respond(
                    200,
                    json={"reg": "0358300000826000044", "title": "t", "fz": "44", "price": 1.0},
                )
                tender = await get_tender(ctx, reg_number="0358300000826000044")
        assert tender.source_provider == "damia"
