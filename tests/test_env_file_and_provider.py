"""Загрузка `.env`, флаг `--providers` и аргумент `provider` у тулзов."""

from __future__ import annotations

import os

import pytest

from mcp_zakupki.config import AppConfig
from mcp_zakupki.context import ServiceContext
from mcp_zakupki.env_file import find_env_file, load_env_file, parse_env_file
from mcp_zakupki.errors import ValidationError
from mcp_zakupki.providers.base import BaseProvider, ProviderCapability, ProviderInfo
from mcp_zakupki.tools.get_supplier_stats import get_supplier_stats
from mcp_zakupki.tools.search_tenders import search_tenders


class TestEnvFile:
    def test_parses_quotes_comments_and_export(self, tmp_path) -> None:
        path = tmp_path / ".env"
        path.write_text(
            "\n".join(
                [
                    "# комментарий",
                    "MCP_ZAKUPKI_PROVIDERS=eis_public,eis_official",
                    "export MCP_ZAKUPKI_EIS_TOKEN=abc",
                    'MCP_ZAKUPKI_EIS_CERT="C:\\certs\\cert.pfx"',
                    "MCP_ZAKUPKI_EIS_CERT_PASSWORD='pa ss'",
                    "MCP_ZAKUPKI_EIS_BASE=https://int44.example/eis # хвост",
                    "БЕЗ_ЗНАКАЧЕНИЯ",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        values = parse_env_file(path)
        assert values["MCP_ZAKUPKI_PROVIDERS"] == "eis_public,eis_official"
        assert values["MCP_ZAKUPKI_EIS_TOKEN"] == "abc"
        assert values["MCP_ZAKUPKI_EIS_CERT"] == "C:\\certs\\cert.pfx"
        assert values["MCP_ZAKUPKI_EIS_CERT_PASSWORD"] == "pa ss"
        assert values["MCP_ZAKUPKI_EIS_BASE"] == "https://int44.example/eis"

    def test_existing_environment_wins(self, tmp_path, monkeypatch) -> None:
        path = tmp_path / ".env"
        path.write_text("MCP_ZAKUPKI_LOG_LEVEL=DEBUG\n", encoding="utf-8")
        monkeypatch.setenv("MCP_ZAKUPKI_LOG_LEVEL", "WARNING")
        applied = load_env_file(path)
        assert "MCP_ZAKUPKI_LOG_LEVEL" not in applied
        assert os.environ["MCP_ZAKUPKI_LOG_LEVEL"] == "WARNING"

    def test_new_values_are_applied(self, tmp_path, monkeypatch) -> None:
        path = tmp_path / ".env"
        path.write_text("MCP_ZAKUPKI_EIS_SENDER=SYS\n", encoding="utf-8")
        monkeypatch.delenv("MCP_ZAKUPKI_EIS_SENDER", raising=False)
        applied = load_env_file(path)
        assert applied == {"MCP_ZAKUPKI_EIS_SENDER": "SYS"}
        assert os.environ["MCP_ZAKUPKI_EIS_SENDER"] == "SYS"

    def test_explicit_path_disables_the_search(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("MCP_ZAKUPKI_ENV_FILE", str(tmp_path / "missing.env"))
        assert find_env_file() is None
        assert load_env_file() == {}

    def test_missing_file_is_not_an_error(self, tmp_path) -> None:
        assert load_env_file(tmp_path / "missing.env") == {}


class TestProvidersFlag:
    def test_flag_overrides_env_chain(self, monkeypatch, capsys) -> None:
        from mcp_zakupki import server

        monkeypatch.setenv("MCP_ZAKUPKI_PROVIDERS", "eis_public")
        assert server.main(["--providers", "eis_official,eis_public", "--check-config"]) == 0
        out = capsys.readouterr().out
        assert "provider_chain:      eis_official,eis_public" in out

    def test_flag_drops_duplicates(self, monkeypatch, capsys) -> None:
        from mcp_zakupki import server

        assert server.main(["--providers", "eis_public,eis_public", "--check-config"]) == 0
        out = capsys.readouterr().out
        assert "provider_chain:      eis_public" in out

    def test_empty_flag_is_a_config_error(self, monkeypatch) -> None:
        from mcp_zakupki import server

        with pytest.raises(SystemExit):
            server.main(["--providers", " , ", "--check-config"])


class _FakeProvider(BaseProvider):
    """Провайдер-заглушка: запоминает, к нему ли пришёл вызов."""

    def __init__(self, name: str, *, configured: bool = True) -> None:
        self._name = name
        self._configured = configured
        self.calls: list[str] = []

    @property
    def info(self) -> ProviderInfo:
        return ProviderInfo(
            name=self._name,
            label=self._name,
            capabilities=ProviderCapability.SEARCH | ProviderCapability.SUPPLIER_STATS,
            requires_auth=True,
        )

    @property
    def is_configured(self) -> bool:
        return self._configured

    async def search_tenders(self, filter_):
        self.calls.append("search_tenders")
        from mcp_zakupki.schemas import SearchMeta, SearchResult

        return SearchResult(
            query_echo={},
            search_meta=SearchMeta(took_ms=0, source=self._name, cache_hit=False),
        )

    async def get_supplier_stats(self, *, inn=None, ogrn=None, period_from=None, period_to=None):
        self.calls.append("get_supplier_stats")
        from datetime import UTC, datetime

        from mcp_zakupki.schemas import OrgHistorySummary

        return OrgHistorySummary(
            org_inn=inn or "",
            org_role="supplier",
            period_from=period_from or "",
            period_to=period_to or "",
            fetched_at=datetime.now(UTC),
            source_provider=self._name,
        )


@pytest.mark.asyncio
class TestProviderArgument:
    async def test_unknown_provider_is_rejected(self, app_config) -> None:
        async with ServiceContext(app_config) as ctx:
            with pytest.raises(ValidationError):
                await search_tenders(ctx, query="бумага", provider="nope")

    async def test_provider_is_routed_to_the_named_source(self, app_config) -> None:
        official = _FakeProvider("eis_official")
        public = _FakeProvider("eis_public")
        app_config = AppConfig.from_env({
            "MCP_ZAKUPKI_CACHE_DB": str(app_config.cache_db),
            "MCP_ZAKUPKI_EIS_TOKEN": "t",
            "MCP_ZAKUPKI_EIS_SENDER": "S",
        })
        async with ServiceContext(app_config) as ctx:
            ctx.resolver._chain = [public, official]
            await search_tenders(ctx, query="бумага", provider="eis_official")
            assert official.calls == ["search_tenders"]
            assert public.calls == []

    async def test_provider_is_part_of_the_cache_key(self, app_config) -> None:
        """Сводка одного провайдера не должна отдаваться за другой."""
        official = _FakeProvider("eis_official")
        public = _FakeProvider("eis_public")
        async with ServiceContext(app_config) as ctx:
            ctx.resolver._chain = [public, official]
            await get_supplier_stats(ctx, inn="7707083893", provider="eis_official")
            await get_supplier_stats(ctx, inn="7707083893", provider="eis_public")
            assert official.calls == ["get_supplier_stats"]
            assert public.calls == ["get_supplier_stats"]
            cached = await ctx.cache.get_org_history(
                "7707083893", "supplier", "2024-01-01", _today(), source_key="eis_official"
            )
            assert cached is not None
            assert cached["provider"] == "eis_official"

    async def test_hosted_mode_rejects_provider(self, app_config) -> None:
        hosted_cfg = AppConfig.from_env({
            "MCP_ZAKUPKI_CACHE_DB": str(app_config.cache_db),
            "MCP_ZAKUPKI_ATOMNO_API_KEY": "key",
        })
        async with ServiceContext(hosted_cfg) as ctx:
            with pytest.raises(ValidationError):
                await search_tenders(ctx, query="бумага", provider="eis_public")


@pytest.mark.asyncio
class TestPing:
    async def test_ping_reports_provider_status(self) -> None:
        from mcp_zakupki import server

        result = await server.ping()
        assert result["ok"] is True
        assert "provider_status" in result
        assert "configured_providers" in result
        assert set(result["provider_status"]) >= {"eis_public", "eis_official"}


@pytest.mark.asyncio
class TestOrgHistoryCacheMigration:
    async def test_old_cache_is_migrated_and_kept(self, tmp_path) -> None:
        """Кэш сводок без source_key должен переехать без потери записей."""
        import aiosqlite

        from mcp_zakupki.cache import CacheStore

        db_path = tmp_path / "legacy.sqlite"
        async with aiosqlite.connect(db_path) as db:
            await db.execute(
                "CREATE TABLE cache_org_history ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, org_inn TEXT NOT NULL, "
                "org_role TEXT NOT NULL, period_from DATE NOT NULL, period_to DATE NOT NULL, "
                "summary_json TEXT NOT NULL, provider TEXT NOT NULL, "
                "fetched_at DATETIME NOT NULL, cache_until DATETIME NOT NULL, "
                "UNIQUE(org_inn, org_role, period_from, period_to))"
            )
            await db.execute(
                "INSERT INTO cache_org_history (org_inn, org_role, period_from, period_to, "
                "summary_json, provider, fetched_at, cache_until) VALUES (?,?,?,?,?,?,?,?)",
                (
                    "7707083893",
                    "supplier",
                    "2026-01-01",
                    "2026-12-31",
                    '{"org_inn": "7707083893"}',
                    "eis_public",
                    "2026-12-21 10:00:00",
                    "2099-12-31 10:00:00",
                ),
            )
            await db.commit()

        store = CacheStore(db_path)
        await store.init()
        try:
            legacy = await store.get_org_history(
                "7707083893", "supplier", "2026-01-01", "2026-12-31"
            )
            assert legacy is not None
            assert legacy["provider"] == "eis_public"
            # Сводка другого провайдера — отдельная запись.
            other = await store.get_org_history(
                "7707083893",
                "supplier",
                "2026-01-01",
                "2026-12-31",
                source_key="eis_official",
            )
            assert other is None
        finally:
            await store.close()


def _today() -> str:
    from datetime import date

    return date.today().isoformat()
