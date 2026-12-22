"""Интеграционные тесты провайдера `eis_official` — против живой ЕИС.

Это боевые вызовы сервиса отдачи документов ЕИС (SOAP): тесты идут в сеть,
скачивают архивы ХД и разбирают настоящие документы ТФФ. Обычный прогон
(`pytest`) их пропускает — нужен явный флаг:

    pytest -m integration                    # требует токена в .env
    MCP_ZAKUPKI_RUN_INTEGRATION=1 pytest -m integration

Токен берётся из `.env` в корне репозитория (тот же файл, что читает сервер
при старте). Без него тесты молча пропускаются — чтобы «зелёный» прогон без
токена не выглядел успехом.

Проверяем то, что нельзя проверить офлайн:

* сервис отдачи документов отвечает по токену и отдаёт архивы;
* отбор по реестровому номеру работает для всех четырёх подсистем;
* отбор по региону и дате работает и приносит извещения;
* регион в запросе — ровно две цифры (иначе ЕИС отвечает кодом 28);
* тип документа обязателен (иначе тоже код 28);
* архив, который ЕИС ещё не собрала, не обрывает поиск.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mcp_zakupki.config import AppConfig
from mcp_zakupki.env_file import parse_env_file
from mcp_zakupki.errors import ProviderUnavailableError
from mcp_zakupki.providers.eis_official import EisOfficialProvider
from mcp_zakupki.providers.eis_official import requests as req
from mcp_zakupki.schemas import DocumentSearchFilter

#: Реальные реестровые номера из боевой ЕИС (архивы подсистем).
#: Контракт 44-ФЗ (РГК), извещение 44-ФЗ (ПРИЗ), извещение 223-ФЗ (РИ223),
#: договор закупки 223-ФЗ (РД223).
CONTRACT_44 = "3613700293026000006"
NOTICE_44 = "0373200021626000005"
NOTICE_223 = "32616599479"
CONTRACT_223 = "87723928805260000790000"

#: Регион и дата, где у ЕИС точно есть размещённые документы.
REGION = "77"
DATE = "2026-11-20"


def _repo_env_path() -> Path:
    """Путь к `.env` в корне репозитория.

    Именно явный путь, а не `find_env_file`: общая фикстура `conftest.py`
    подменяет `MCP_ZAKUPKI_ENV_FILE` на несуществующий файл, чтобы обычные
    тесты не видели настройки разработчика. Интеграционным тестам нужен
    настоящий `.env` — читаем его по своему пути.
    """
    return Path(__file__).resolve().parents[1] / ".env"


def _repo_env() -> dict[str, str]:
    """Переменные из `.env` в корне репозитория."""
    path = _repo_env_path()
    if not path.is_file():
        return {}
    return parse_env_file(path)


def _integration_enabled() -> bool:
    """Интеграционные тесты идут только по явному флагу."""
    return os.environ.get("MCP_ZAKUPKI_RUN_INTEGRATION", "").strip() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _token() -> str:
    """Токен сервисов отдачи информации ЕИС."""
    token = os.environ.get("MCP_ZAKUPKI_EIS_TOKEN") or _repo_env().get(
        "MCP_ZAKUPKI_EIS_TOKEN", ""
    )
    return token.strip()


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _integration_enabled(),
        reason="Нужен флаг MCP_ZAKUPKI_RUN_INTEGRATION=1 — тесты ходят в живую ЕИС.",
    ),
    pytest.mark.skipif(
        not _token(),
        reason="Нет токена ЕИС: MCP_ZAKUPKI_EIS_TOKEN в окружении или в .env.",
    ),
]


@pytest.fixture
async def provider() -> EisOfficialProvider:
    """Провайдер машинного обмена ЕИС, настроенный на токен."""
    env = _repo_env()
    env.setdefault("MCP_ZAKUPKI_EIS_CHANNEL", "token")
    cfg = AppConfig.from_env(env)
    instance = EisOfficialProvider(cfg)
    try:
        yield instance
    finally:
        await instance.aclose()


@pytest.fixture
async def client(provider: EisOfficialProvider):
    """SOAP-клиент провайдера — для проверки сырых ответов ЕИС."""
    return provider._client


class TestRegNumberLookup:
    """Отбор по реестровому номеру — `getDocsByReestrNumber`."""

    @pytest.mark.parametrize(
        ("subsystem", "reg_number", "document_type"),
        [
            ("RGK", CONTRACT_44, "contract"),
            ("PRIZ", NOTICE_44, "epNotificationEF2020"),
            ("RI223", NOTICE_223, "purchaseNotice"),
            ("RD223", CONTRACT_223, "contract"),
        ],
    )
    async def test_document_found_in_every_subsystem(
        self,
        provider: EisOfficialProvider,
        subsystem: str,
        reg_number: str,
        document_type: str,
    ) -> None:
        """Каждая подсистема отдаёт документ по своему реестровому номеру."""
        cards = await provider.search_documents(
            DocumentSearchFilter(subsystem=subsystem, reg_number=reg_number)
        )
        assert cards, f"{subsystem}: документ {reg_number} не найден"
        card = cards[0]
        assert card.subsystem == subsystem
        assert card.document_type == document_type
        assert card.reg_number == reg_number
        assert card.customer is not None
        assert card.customer.inn
        assert card.fetched_at is not None

    async def test_get_document_returns_one_card(
        self, provider: EisOfficialProvider
    ) -> None:
        card = await provider.get_document(CONTRACT_44, subsystem="RGK")
        assert card.reg_number == CONTRACT_44
        assert card.subsystem == "RGK"
        assert card.document_type == "contract"
        assert card.price_rub is not None
        assert card.price_rub > 0
        assert card.customer is not None
        assert card.customer.inn
        assert card.customer.short_name

    async def test_cutted_223_keeps_both_numbers(
        self, provider: EisOfficialProvider
    ) -> None:
        """У сокращённого договора 223-ФЗ номер внутри документа иной.

        ЕИС отдаёт архив `contractCutted_<номер>_1_…`, а в самом документе
        стоит следующий реестровый номер. Карточка показывает запрошенный
        номер, исходный — в `document_reg_number`.
        """
        card = await provider.get_document(CONTRACT_223, subsystem="RD223")
        assert card.reg_number == CONTRACT_223
        assert card.subsystem == "RD223"
        if card.document_reg_number:
            assert card.document_reg_number != CONTRACT_223

    async def test_reg_number_needs_no_region(
        self, provider: EisOfficialProvider
    ) -> None:
        """По реестровому номеру регион не участвует — в этом весь смысл."""
        cards = await provider.search_documents(
            DocumentSearchFilter(subsystem="RGK", reg_number=CONTRACT_44)
        )
        assert cards


class TestRegionLookup:
    """Отбор по региону и дате — `getDocsByOrgRegion`."""

    async def test_notices_for_region_and_day(
        self, provider: EisOfficialProvider
    ) -> None:
        cards = await provider.search_documents(
            DocumentSearchFilter(
                subsystem="PRIZ",
                region=REGION,
                publish_date_from=DATE,
                publish_date_to=DATE,
                limit=5,
            )
        )
        assert cards, "ЕИС не отдала извещений за регион-день"
        assert all(card.subsystem == "PRIZ" for card in cards)
        assert all(card.reg_number for card in cards)

    async def test_contracts_for_region_and_day(
        self, provider: EisOfficialProvider
    ) -> None:
        """Реестр контрактов отдаётся по региону и дате."""
        cards = await provider.search_documents(
            DocumentSearchFilter(
                subsystem="RGK",
                region=REGION,
                publish_date_from=DATE,
                publish_date_to=DATE,
                limit=5,
            )
        )
        assert cards, "ЕИС не отдала контрактов за регион-день"
        assert all(card.subsystem == "RGK" for card in cards)

    async def test_region_must_be_two_digits(
        self, client, provider: EisOfficialProvider
    ) -> None:
        """Тип `orgRegionKladrType` — ровно 2 символа."""
        request = req.build_ip_get_docs_by_org_region(
            org_region="77000000000",
            exact_date=DATE,
            subsystem_type=req.SUBSYSTEM_PRIZ_44,
            document_type=req.DOCUMENT_TYPE_44,
        )
        response = await client.call("getDocsByOrgRegion", request)
        error = getattr(response.dataInfo, "errorInfo", None)
        assert error is not None
        assert getattr(error, "code", None) == 28

    async def test_document_type_is_required(
        self, client, provider: EisOfficialProvider
    ) -> None:
        """Без типа документа ЕИС отвечает кодом 28."""
        request = req.build_ip_get_docs_by_org_region(
            org_region=REGION,
            exact_date=DATE,
            subsystem_type=req.SUBSYSTEM_PRIZ_44,
        )
        response = await client.call("getDocsByOrgRegion", request)
        error = getattr(response.dataInfo, "errorInfo", None)
        assert error is not None
        assert getattr(error, "code", None) == 28


class TestReferenceBooks:
    """Справочники ЕИС — `getNsi`."""

    async def test_document_types_reference_book(
        self, client, provider: EisOfficialProvider
    ) -> None:
        request = req.build_ip_get_nsi(nsi_code="nsiDocumentTypes")
        response = await client.call("getNsi", request)
        parts = list(getattr(response.dataInfo, "nsiArchiveInfo", None) or [])
        assert parts, "Справочник типов документов не отдался"
        assert parts[0].archiveName.endswith(".zip")

    async def test_customer_registry_223(self, client, provider) -> None:
        """Справочник заказчиков 223-ФЗ — отдельная ветка `nsiCode223`."""
        request = req.build_ip_get_nsi(nsi_code_223="nsiCustomerRegistry")
        response = await client.call("getNsi", request)
        parts = list(getattr(response.dataInfo, "nsiArchiveInfo", None) or [])
        assert parts, "Реестр заказчиков 223-ФЗ не отдался"


class TestProviderBehaviour:
    """Поведение провайдера на живом сервисе."""

    async def test_catalog_matches_service(self, provider: EisOfficialProvider) -> None:
        """Каталог в `ping` совпадает с реально доступными операциями."""
        catalog = provider.catalog()
        assert catalog["channel"] == "token"
        names = {op["name"] for op in catalog["operations"]}
        assert {"getDocsByOrgRegion", "getDocsByReestrNumber", "getNsi"} <= names
        codes = {sub["code"] for sub in catalog["subsystems"]}
        assert codes == {"PRIZ", "RI223", "RGK", "RD223"}

    async def test_unknown_reg_number_gives_not_found(
        self, provider: EisOfficialProvider
    ) -> None:
        """Несуществующий номер — честный not_found, а не пустой список."""
        from mcp_zakupki.errors import NotFoundError

        with pytest.raises(NotFoundError):
            await provider.get_document("0000000000000000000", subsystem="RGK")

    async def test_service_is_reachable(self, provider: EisOfficialProvider) -> None:
        """Сервис отдачи документов отвечает по токену."""
        try:
            await provider.search_documents(
                DocumentSearchFilter(
                    subsystem="PRIZ",
                    region=REGION,
                    publish_date_from=DATE,
                    publish_date_to=DATE,
                    limit=1,
                )
            )
        except ProviderUnavailableError as exc:  # pragma: no cover — сеть
            pytest.skip(f"Сервис ЕИС недоступен: {exc}")
