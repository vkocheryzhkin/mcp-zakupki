"""Сборка конфигурации `atomno-mcp-zakupki` из переменных окружения.

Все env-переменные имеют префикс `MCP_ZAKUPKI_` (канон семьи —
см. PRODUCTS/ATOMNO/AGENTS.md §2 Naming convention).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__

DEFAULT_CACHE_FILENAME = "mcp_zakupki_cache.sqlite"


def user_data_dir(*, app: str = "atomno") -> Path:
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    else:
        root = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    dest = root / app
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def default_cache_db_path() -> Path:
    return user_data_dir() / DEFAULT_CACHE_FILENAME
# Официальный публичный ЕИС первым. Покупные посредники — только если явно
# указаны в MCP_ZAKUPKI_PROVIDERS и задан ключ.
DEFAULT_PROVIDER_CHAIN = ("eis_public",)
DEFAULT_USER_AGENT = f"atomno-mcp-zakupki/{__version__} (+https://github.com/atomno-mcp/mcp-zakupki)"
DEFAULT_RPS = 30
DEFAULT_HTTP_TIMEOUT = 30.0
#: Дневной лимит запросов без ключа Atomno. 0 — без лимита (по умолчанию).
#: Оператор может включить fair-use лимит через MCP_ZAKUPKI_BYOK_DAILY_LIMIT.
DEFAULT_BYOK_DAILY_LIMIT = 0

#: Корни интеграции ЕИС. Каналу token (доступ по токену физического лица)
#: отвечает `int.zakupki.gov.ru`; каналу system (mTLS) — `int44.zakupki.gov.ru`.
DEFAULT_EIS_BASE_TOKEN = "https://int.zakupki.gov.ru/eis-integration"
DEFAULT_EIS_BASE_SYSTEM = "https://int44.zakupki.gov.ru/eis-integration"

ENV_ATOMNO_API_KEY = "MCP_ZAKUPKI_ATOMNO_API_KEY"
ENV_ATOMNO_API_KEY_LEGACY = "MCP_ZAKUPKI_API_KEY"
# Deprecated v0.1.1 — html_fallback удалён из open-клиента; env игнорируется.
ENV_ALLOW_HTML = "MCP_ZAKUPKI_ALLOW_HTML_SCRAPING"


@dataclass(frozen=True)
class ProvidersConfig:
    """Креды для подключаемых провайдеров. Любой может быть None."""

    damia_key: str | None = None
    gosplan_key: str | None = None
    gosplan_base: str = "https://v2.gosplan.info"
    navodki_key: str | None = None
    # --- SOAP-канал ЕИС (машинный обмен) ---
    # Токен сервисов отдачи информации ЕИС (личный кабинет).
    eis_token: str | None = None
    # Корень интеграции ЕИС. Пусто — берётся канал-зависимое значение:
    # каналу token нужен int.zakupki.gov.ru (доступ по токену, без
    # клиентского сертификата), каналу system — int44.zakupki.gov.ru
    # (доступ по сертификату, mTLS).
    eis_base: str = ""
    # Код системы отправителя — сверяется ЕИС с сертификатом.
    eis_sender: str | None = None
    # Канал обмена: token — сервис отдачи для физлиц и ИП (getDocsIP),
    # доступ по текстовому токену после саморегистрации; system — сервис
    # отдачи для интеграторов (getDocsMIS), доступ по сертификату.
    eis_channel: str = "token"
    # Клиентский сертификат внешней системы (двусторонний TLS).
    eis_cert: str | None = None
    eis_cert_key: str | None = None
    eis_cert_password: str | None = None
    # Локальный TLS-прокси (stunnel из КриптоПро CSP), который сам предъявляет
    # сертификат ЕИС: http://127.0.0.1:8843. Тогда TLS делает не клиент, а
    # прокси, и приложение говорит с ним обычным HTTP.
    eis_proxy: str | None = None
    # PROD — промышленная эксплуатация ЕИС, TEST — тестовые данные.
    eis_mode: str = "PROD"
    # Локальный кэш справочника СПЗ (ИНН → регион и код СПЗ). Нужен, чтобы
    # искать документы ЕИС по ИНН заказчика: машинный канал отбирает их по
    # региону. Пусто — кэш выключен, поиск по ИНН в машинном канале
    # недоступен (по ИНН работает публичный реестр ЕИС).
    eis_spz_cache: str = ""
    pro_api_key: str | None = None
    pro_base: str = "https://api.atomno-mcp.ru/zakupki/v1"

    @property
    def eis_base_url(self) -> str:
        """Корень интеграции ЕИС (явный или канал-зависимый)."""
        if self.eis_base:
            return self.eis_base.rstrip("/")
        return (
            DEFAULT_EIS_BASE_TOKEN
            if self.eis_channel == "token"
            else DEFAULT_EIS_BASE_SYSTEM
        )

    @property
    def eis_mis_url(self) -> str:
        """Сервис отдачи документов ЕИС для интеграторов (GetDocsMIS)."""
        return f"{self.eis_base_url}/services-mis/getDocsMis"

    @property
    def eis_ip_url(self) -> str:
        """Сервис отдачи документов ЕИС для физлиц и ИП (GetDocsIP)."""
        return f"{self.eis_base_url}/services/getDocsIP"

    @property
    def eis_org_url(self) -> str:
        """Адрес сервиса сведений об организациях ЕИС (GetDocsOrganization)."""
        return f"{self.eis_base_url}/services/getDocsOrganization"


@dataclass(frozen=True)
class AppConfig:
    """Корневая конфигурация (агрегатор всех настроек)."""

    cache_db: Path
    providers: ProvidersConfig
    chain: tuple[str, ...] = DEFAULT_PROVIDER_CHAIN
    rps: int = DEFAULT_RPS
    http_timeout_s: float = DEFAULT_HTTP_TIMEOUT
    user_agent: str = DEFAULT_USER_AGENT
    http_proxy: str | None = None
    log_level: str = "INFO"
    allow_html_scraping: bool = False
    byok_daily_limit: int = DEFAULT_BYOK_DAILY_LIMIT
    solve_anubis: bool = True
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def atomno_api_key(self) -> str | None:
        return self.providers.pro_api_key

    @property
    def hosted_mode_enabled(self) -> bool:
        return bool(self.atomno_api_key)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> AppConfig:
        e = env if env is not None else os.environ

        cache_db_raw = e.get("MCP_ZAKUPKI_CACHE_DB")
        cache_db = Path(cache_db_raw) if cache_db_raw else default_cache_db_path()

        chain_raw = e.get("MCP_ZAKUPKI_PROVIDERS")
        chain = (
            tuple(p.strip() for p in chain_raw.split(",") if p.strip())
            if chain_raw
            else DEFAULT_PROVIDER_CHAIN
        )

        allow_html = False  # v0.1.1: html_fallback удалён; MCP_ZAKUPKI_ALLOW_HTML_SCRAPING игнорируется
        if _truthy(e.get(ENV_ALLOW_HTML)):
            import logging

            logging.getLogger(__name__).warning(
                "%s игнорируется: html_fallback удалён из open-клиента v0.1.1.",
                ENV_ALLOW_HTML,
            )
        chain = _normalize_chain(chain)

        rps_raw = e.get("MCP_ZAKUPKI_RPS")
        rps = int(rps_raw) if rps_raw and rps_raw.isdigit() else DEFAULT_RPS

        byok_limit_raw = e.get("MCP_ZAKUPKI_BYOK_DAILY_LIMIT")
        byok_limit = (
            int(byok_limit_raw)
            if byok_limit_raw and byok_limit_raw.isdigit()
            else DEFAULT_BYOK_DAILY_LIMIT
        )

        atomno_key = _strip_or_none(e.get(ENV_ATOMNO_API_KEY)) or _strip_or_none(
            e.get(ENV_ATOMNO_API_KEY_LEGACY)
        )

        return cls(
            cache_db=cache_db,
            providers=ProvidersConfig(
                damia_key=_strip_or_none(e.get("MCP_ZAKUPKI_DAMIA_KEY")),
                gosplan_key=_strip_or_none(e.get("MCP_ZAKUPKI_GOSPLAN_KEY")),
                gosplan_base=e.get("MCP_ZAKUPKI_GOSPLAN_BASE", "https://v2.gosplan.info"),
                navodki_key=_strip_or_none(e.get("MCP_ZAKUPKI_NAVODKI_KEY")),
                eis_token=_strip_or_none(e.get("MCP_ZAKUPKI_EIS_TOKEN")),
                eis_base=e.get("MCP_ZAKUPKI_EIS_BASE", "").rstrip("/"),
                eis_sender=_strip_or_none(e.get("MCP_ZAKUPKI_EIS_SENDER")),
                eis_channel=e.get("MCP_ZAKUPKI_EIS_CHANNEL", "token").lower(),
                eis_cert=_strip_or_none(e.get("MCP_ZAKUPKI_EIS_CERT")),
                eis_cert_key=_strip_or_none(e.get("MCP_ZAKUPKI_EIS_CERT_KEY")),
                eis_cert_password=_strip_or_none(e.get("MCP_ZAKUPKI_EIS_CERT_PASSWORD")),
                eis_proxy=_strip_or_none(e.get("MCP_ZAKUPKI_EIS_PROXY")),
                eis_mode=e.get("MCP_ZAKUPKI_EIS_MODE", "PROD").upper(),
                eis_spz_cache=e.get("MCP_ZAKUPKI_EIS_SPZ_CACHE", "").strip(),
                pro_api_key=atomno_key,
                pro_base=e.get("MCP_ZAKUPKI_PRO_BASE", "https://api.atomno-mcp.ru/zakupki/v1"),
            ),
            chain=chain,
            rps=rps,
            http_timeout_s=float(e.get("MCP_ZAKUPKI_HTTP_TIMEOUT", DEFAULT_HTTP_TIMEOUT)),
            user_agent=e.get("MCP_ZAKUPKI_USER_AGENT", DEFAULT_USER_AGENT),
            http_proxy=_strip_or_none(e.get("MCP_ZAKUPKI_HTTP_PROXY")),
            log_level=e.get("MCP_ZAKUPKI_LOG_LEVEL", "INFO"),
            allow_html_scraping=allow_html,
            byok_daily_limit=byok_limit,
            solve_anubis=_truthy(e.get("MCP_ZAKUPKI_SOLVE_ANUBIS", "1")),
        )

    def provider_status(self) -> dict[str, bool]:
        """Which network providers have credentials configured."""
        p = self.providers
        return {
            "eis_public": "eis_public" in self.chain,
            "damia": bool(p.damia_key),
            "gosplan": bool(p.gosplan_key),
            "navodki": bool(p.navodki_key),
            # SOAP-провайдер `eis_official`: каналу token нужен только
            # текстовый токен, каналу system — токен и код системы отправителя.
            "eis_official": bool(p.eis_token)
            and (p.eis_channel != "system" or bool(p.eis_sender)),
            "atomno_hosted": self.hosted_mode_enabled,
        }

    @property
    def any_network_provider_configured(self) -> bool:
        """True if hosted, official public EIS, or a BYOK provider can serve network tools."""
        if self.hosted_mode_enabled:
            return True
        if "eis_public" in self.chain:
            return True
        status = self.provider_status()
        return any(
            status[k]
            for k in ("damia", "gosplan", "navodki", "eis_official")
        )


def _normalize_chain(chain: tuple[str, ...]) -> tuple[str, ...]:
    return normalize_provider_chain(chain)


def normalize_provider_chain(chain: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Нормализовать цепочку провайдеров: без дублей, без удалённых провайдеров."""
    out: list[str] = []
    seen: set[str] = set()
    for name in chain:
        if name in seen:
            continue
        if name == "html_fallback":
            continue
        out.append(name)
        seen.add(name)
    return tuple(out)


def _truthy(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _strip_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    s = value.strip()
    return s or None
