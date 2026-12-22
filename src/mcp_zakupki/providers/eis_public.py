"""Официальный публичный источник ЕИС: zakupki.gov.ru.

Без токена машинного обмена сайт отдаёт HTML-поиск, карточку организации,
реестр недобросовестных поставщиков и XML-печатную форму извещения.
Сводную аналитику объёмов (как у покупного посредника) сайт не считает —
это честный отказ, не пустая сводка.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from selectolax.parser import HTMLParser, Node

from ..config import AppConfig
from ..errors import NotFoundError, ParseError, ProviderUnavailableError, ValidationError
from ..schemas import (
    CONTRACT_STATUS_ORDER,
    ContractCard,
    ContractStatus,
    Customer,
    DocumentCard,
    DocumentSearchFilter,
    LawType,
    OrgHistorySummary,
    Platform,
    SearchMeta,
    SearchResult,
    Tender,
    TenderSearchFilter,
    TenderStatus,
)
from ..search_contract import MAX_PAGE, validate_public_search
from .base import BaseProvider, ProviderCapability, ProviderInfo
from .eis_notice_xml import (
    EZT20_CARD_PATH,
    is_notice_number,
    parse_notice_xml,
    print_links_223,
    public_eis_url,
)
from .eis_official.subsystems import (
    PRIZ,
    RD223,
    RGK,
    RI223,
    default_document_type,
)
from .eis_regions import REGION_NAMES, normalize_customer_regions
from .html_fallback import (
    _BASE as _EIS_BASE,
)
from .html_fallback import _VIEW_HTML, _VIEW_XML
from .http_client import HttpAdapter

logger = logging.getLogger(__name__)

_SEARCH_PATH = "/epz/order/extendedsearch/results.html"
_ORG_SEARCH_PATH = "/epz/organization/search/results.html"
_RNP_SEARCH_PATH = "/epz/dishonestsupplier/search/results.html"
#: Реестр контрактов 44-ФЗ и реестр договоров закупки 223-ФЗ.
_CONTRACT_SEARCH_PATH = "/epz/contract/search/results.html"
_CONTRACT223_SEARCH_PATH = "/epz/contractfz223/search/results.html"

_NO_RECORDS_RE = re.compile(
    r"Поиск не дал результатов|noRecords",
    re.IGNORECASE,
)
#: Ссылка «контракты заказчика» в карточке организации: параметр
#: `customerIdOrg` — единственный способ отобрать контракты 44-ФЗ по ИНН.
_CUSTOMER_REGISTRY_LINK_RE = re.compile(
    r'href="(/epz/contract/search/results\.html\?[^"]*)"'
)
#: Сколько страниц выдачи перебираем, когда фильтр статуса применяется локально.
_STATUS_SCAN_PAGES = 3
_PRICE_RE = re.compile(
    r"([\d\s\u00a0]+(?:[.,]\d{1,2})?)\s*(?:₽|руб)",
    re.IGNORECASE,
)
_INN_RE = re.compile(r"\b(\d{10}|\d{12})\b")
# Подписи блока с заказчиком в реестре ЕИС — по убыванию приоритета.
# Для «Запроса котировок» заказчиком выступает организация, осуществляющая
# размещение; когда есть оба блока, важнее «Заказчик».
_CUSTOMER_LABELS = (
    ("заказчик", "заказчики"),
    ("организация, осуществляющая размещение",),
)
_HTML_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9",
}

_ANALYTICS_UNAVAILABLE = (
    "Сводная статистика поставщика (объёмы, средние, помесячно) на "
    "официальном сайте zakupki.gov.ru без токена машинного обмена недоступна. "
    "Покупной посредник отключён. Машинный обмен ЕИС (SOAP getDocsIP) "
    "требует регистрацию на портале и токен — без аккредитации его не выдают."
)


class EisPublicProvider(BaseProvider):
    """Публичные страницы и XML-печатные формы zakupki.gov.ru."""

    def __init__(self, config: AppConfig, *, http: HttpAdapter | None = None) -> None:
        self._config = config
        self._http = http or HttpAdapter(config)
        self._owns_http = http is None

    @property
    def info(self) -> ProviderInfo:
        return ProviderInfo(
            name="eis_public",
            label="ЕИС (zakupki.gov.ru)",
            capabilities=ProviderCapability.SEARCH
            | ProviderCapability.TENDER_DETAILS
            | ProviderCapability.CUSTOMER_HISTORY
            | ProviderCapability.SUPPLIER_STATS
            | ProviderCapability.DOCUMENTS,
            requires_auth=False,
        )

    @property
    def is_configured(self) -> bool:
        return True

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def search_tenders(self, filter_: TenderSearchFilter) -> SearchResult:
        params = _search_params(filter_)
        tree = await self._search_page(params)
        page = int(params["pageNumber"])
        tenders = _page_tenders(tree, page)
        if any(tender.law_type not in filter_.law_type for tender in tenders) and filter_.law_type:
            raise _search_parse_error("ЕИС вернула извещения вне выбранного закона.", "law_filter_mismatch")
        tenders = _filter_customer_location(tree, params, tenders)
        query = filter_.query
        if query and is_notice_number(query):
            tenders = [
                await self._load_notice(tender, include_documents=False)
                for tender in tenders
                if tender.reg_number == query
            ]
            regions = normalize_customer_regions(filter_.regions)
            if regions and any(
                tender.customer.region_code and tender.customer.region_code not in regions
                for tender in tenders
            ):
                raise _search_parse_error(
                    "Регион заказчика в карточке расходится с фильтром реестра ЕИС.",
                    "notice_region_mismatch",
                )
            return _search_result(filter_, tenders, total=len(tenders))

        return _search_result(filter_, tenders, total=_search_total(tree), next_token=_next_page(tree, page))

    async def _search_page(self, params: dict[str, Any]) -> HTMLParser:
        text = await self._http.get_text(
            f"{_EIS_BASE}{_SEARCH_PATH}",
            provider_name=self.info.label,
            params=params,
            headers=_HTML_HEADERS,
        )
        return HTMLParser(text)

    async def get_tender(
        self,
        reg_number: str,
        *,
        include_documents: bool = True,
        include_protocols: bool = False,
    ) -> Tender:
        if include_protocols:
            raise ValidationError("Публичный источник ЕИС не поддерживает загрузку протоколов.")
        if not is_notice_number(reg_number):
            raise ValidationError("Номер извещения должен содержать 11 или 19–21 цифру.")

        is_223 = len(reg_number) == 11
        tree = await self._search_page(_search_params(TenderSearchFilter(
            query=reg_number, limit=10,
            law_type=[LawType.FZ_223] if is_223 else [LawType.FZ_44, LawType.PP_615],
        )))
        summary = next((item for item in _page_tenders(tree, 1) if item.reg_number == reg_number), None)
        if summary is None and is_223:
            raise NotFoundError(
                f"Извещение {reg_number} не найдено в публичном реестре ЕИС.",
                details={"reg_number": reg_number},
            )
        if summary is None:
            # У старого извещения может остаться печатная форма без строки
            # в реестре. Для таких карточек этап остаётся неизвестным.
            archived = Tender(
                reg_number=reg_number, law_type=LawType.FZ_44, title="",
                customer=Customer(inn="", short_name="—"),
                url_eis=f"{_EIS_BASE}{_VIEW_HTML}?regNumber={reg_number}",
                url_xml=f"{_EIS_BASE}{_VIEW_XML}?regNumber={reg_number}",
                fetched_at=datetime.now(UTC), source_provider=self.name,
            )
            return await self._load_notice(archived, include_documents=include_documents, listed=False)
        return await self._load_notice(summary, include_documents=include_documents)

    async def _load_notice(self, summary: Tender, *, include_documents: bool, listed: bool = True) -> Tender:
        if not summary.url_xml:
            raise ParseError("В карточке 223-ФЗ отсутствует ссылка ЕИС на XML извещения.")
        parts = urlsplit(summary.url_xml)
        try:
            text = await self._http.get_text(
                f"{_EIS_BASE}{parts.path}",
                provider_name=self.info.label,
                params={name: values[0] for name, values in parse_qs(parts.query).items()},
                headers=_HTML_HEADERS,
                expected_404_to_not_found=True,
            )
        except NotFoundError as exc:
            if not listed:
                raise
            raise ProviderUnavailableError(
                "ЕИС показала извещение в реестре, но не вернула его XML.",
                details={"reg_number": summary.reg_number},
            ) from exc
        return parse_notice_xml(text, summary, include_documents=include_documents)

    async def _search_registry_contracts(
        self,
        *,
        inn: str | None = None,
        ogrn: str | None = None,
        reg_number: str | None = None,
        query: str | None = None,
        law_type: list[LawType] | None = None,
        limit: int = 20,
        page: int = 1,
        region: str | None = None,
        price_min_rub: float | None = None,
        price_max_rub: float | None = None,
        contract_date_from: str | None = None,
        contract_date_to: str | None = None,
        publish_date_from: str | None = None,
        publish_date_to: str | None = None,
        status: list[ContractStatus] | None = None,
    ) -> list[ContractCard]:
        """Поиск контрактов (44-ФЗ) и договоров закупки (223-ФЗ).

        Публичные реестры ЕИС:
        `epz/contract/search/results.html` (44-ФЗ) и
        `epz/contractfz223/search/results.html` (223-ФЗ).
        """
        ident = inn or ogrn or reg_number or query
        if not ident:
            raise ValidationError(
                "ЕИС: для поиска контрактов нужен ИНН, ОГРН, реестровый номер "
                "или поисковый запрос.",
                details={"provider": "eis_public"},
            )
        laws = law_type or [LawType.FZ_44, LawType.FZ_223]
        cards: list[ContractCard] = []
        for law in laws:
            if law == LawType.FZ_44:
                path = _CONTRACT_SEARCH_PATH
            elif law == LawType.FZ_223:
                path = _CONTRACT223_SEARCH_PATH
            else:
                continue
            # Отбор по заказчику в реестре 44-ФЗ делается не поиском по
            # строке, а параметром `customerIdOrg` — ссылкой из карточки
            # организации. Поиск по ИНН в `searchString` результата не даёт.
            customer_id = None
            if law == LawType.FZ_44 and (inn or ogrn) and not reg_number:
                customer_id = await self._customer_id_org(inn or ogrn or "")
                if customer_id is None:
                    logger.info(
                        "ЕИС: заказчик %s не найден в реестре организаций — "
                        "отбор по ИНН в реестре контрактов 44-ФЗ невозможен.",
                        inn or ogrn,
                    )
            # ЕИС игнорирует фильтр статуса на сервере, поэтому при его
            # использовании просматриваем несколько страниц выдачи и отбираем
            # статус уже у себя.
            pages = _STATUS_SCAN_PAGES if status else 1
            per_page = 50 if status else max(1, min(50, limit))
            for offset in range(pages):
                params = _contract_search_params(
                    law=law,
                    search=ident,
                    page=page + offset,
                    limit=per_page,
                    region=region,
                    price_min=price_min_rub,
                    price_max=price_max_rub,
                    contract_date_from=contract_date_from,
                    contract_date_to=contract_date_to,
                    publish_date_from=publish_date_from,
                    publish_date_to=publish_date_to,
                    status=status,
                    customer_id_org=customer_id,
                )
                html = await self._http.get_text(
                    f"{_EIS_BASE}{path}",
                    provider_name=self.info.label,
                    params=params,
                    headers=_HTML_HEADERS,
                )
                found = parse_contracts_html(html, law_type=law)
                if status:
                    found = [
                        card
                        for card in found
                        if any(_status_matches(card.status, wanted) for wanted in status)
                    ]
                cards.extend(found)
                if not found:
                    break
        unique: list[ContractCard] = []
        seen: set[str] = set()
        for card in cards:
            if card.reg_number in seen:
                continue
            seen.add(card.reg_number)
            unique.append(card)
        start = max(0, page - 1) * max(1, limit)
        return unique[start : start + max(1, limit)]

    async def _customer_id_org(self, ident: str) -> str | None:
        """Отбор заказчика для реестра контрактов 44-ФЗ (`customerIdOrg`).

        Реестр 44-ФЗ отбирает заказчика не поиском по строке, а параметром
        `customerIdOrg` — значением из ссылки «контракты» в карточке
        организации. Значение содержит наименование, коды СПЗ, ИНН, КПП и
        ОГРН, поэтому собирается из самой карточки, а не выдумывается.
        """
        if not ident:
            return None
        html = await self._http.get_text(
            f"{_EIS_BASE}{_ORG_SEARCH_PATH}",
            provider_name=self.info.label,
            params={"searchString": ident, "morphology": "on"},
            headers=_HTML_HEADERS,
        )
        match = _CUSTOMER_REGISTRY_LINK_RE.search(html)
        if match is None:
            return None
        return _customer_id_org_value(match.group(1))

    async def search_documents(
        self,
        filter_: DocumentSearchFilter,
    ) -> list[DocumentCard]:
        """Документы ЕИС из публичных реестров.

        Подсистемы РГК и РД223 — это реестры контрактов и договоров
        закупки; извещения (ПРИЗ, РИ223) публичный сайт отдаёт через
        `/epz/order/extendedsearch/results.html`, и там карточка извещения
        уже разобрана в `Tender`.
        """
        subsystem = filter_.subsystem
        if subsystem in (PRIZ, RI223):
            return await self._search_notice_documents(filter_)
        cards = await self._search_registry_documents(filter_)
        if not filter_.reg_number:
            return cards
        exact = [
            card for card in cards if card.reg_number == filter_.reg_number
        ]
        return exact or cards

    async def _search_notice_documents(
        self,
        filter_: DocumentSearchFilter,
    ) -> list[DocumentCard]:
        """Извещения о закупке (ПРИЗ, РИ223) как документы ЕИС."""
        laws = list(filter_.law_type) or [LawType.FZ_44, LawType.FZ_223]
        result = await self.search_tenders(
            TenderSearchFilter(
                law_type=laws,
                query=filter_.query,
                regions=[filter_.region] if filter_.region else [],
                customer_inn=filter_.customer_inn,
                customer_ogrn=filter_.customer_ogrn,
                price_min_rub=filter_.price_min_rub,
                price_max_rub=filter_.price_max_rub,
                publish_date_from=filter_.publish_date_from,
                publish_date_to=filter_.publish_date_to,
                limit=filter_.limit,
            )
        )
        cards: list[DocumentCard] = []
        for tender in result.tenders:
            cards.append(_notice_document_card(tender, filter_.subsystem))
        return cards

    async def _search_registry_documents(
        self,
        filter_: DocumentSearchFilter,
    ) -> list[DocumentCard]:
        """Реестры контрактов (РГК) и договоров закупки (РД223)."""
        laws = list(filter_.law_type) or [LawType.FZ_44, LawType.FZ_223]
        if filter_.subsystem == RGK:
            laws = [law for law in laws if law == LawType.FZ_44] or [LawType.FZ_44]
        elif filter_.subsystem == RD223:
            laws = [law for law in laws if law == LawType.FZ_223] or [LawType.FZ_223]
        cards = await self._search_registry_contracts(
            inn=filter_.customer_inn,
            ogrn=filter_.customer_ogrn,
            reg_number=filter_.reg_number,
            query=filter_.query,
            law_type=laws,
            limit=filter_.limit,
            page=filter_.page,
            region=filter_.region,
            price_min_rub=filter_.price_min_rub,
            price_max_rub=filter_.price_max_rub,
            publish_date_from=filter_.publish_date_from,
            publish_date_to=filter_.publish_date_to,
            status=filter_.status,
        )
        return [_registry_document_card(card) for card in cards]

    async def get_document(
        self,
        reg_number: str,
        *,
        subsystem: str | None = None,
        document_type: str | None = None,
    ) -> DocumentCard:
        """Карточка документа ЕИС по реестровому номеру."""
        if subsystem in (PRIZ, RI223):
            tender = await self.get_tender(reg_number)
            return _notice_document_card(tender, subsystem)
        cards = await self._search_registry_contracts(
            reg_number=reg_number,
            limit=1,
            law_type=_laws_for_subsystem(subsystem),
        )
        for card in cards:
            if card.reg_number == reg_number:
                return _registry_document_card(card)
        raise NotFoundError(
            f"Документ {reg_number} не найден в реестрах ЕИС.",
            details={"reg_number": reg_number, "provider": "eis_public"},
        )

    async def get_customer_history(
        self,
        *,
        inn: str | None = None,
        ogrn: str | None = None,
        period_from: str | None = None,
        period_to: str | None = None,
    ) -> OrgHistorySummary:
        ident = inn or ogrn or ""
        if not ident:
            raise ParseError(
                "ЕИС: для карточки заказчика нужен ИНН или ОГРН.",
                details={"provider": "eis_public"},
            )
        org_html = await self._http.get_text(
            f"{_EIS_BASE}{_ORG_SEARCH_PATH}",
            provider_name=self.info.label,
            params={
                "searchString": ident,
                "morphology": "on",
                "pageNumber": "1",
                "recordsPerPage": "_10",
            },
        )
        card = parse_org_html(org_html, ident)
        if card is None:
            raise NotFoundError(
                f"Организация {ident} не найдена в реестре организаций ЕИС.",
                details={"inn": inn, "ogrn": ogrn, "provider": "eis_public"},
            )
        rnp_html = await self._http.get_text(
            f"{_EIS_BASE}{_RNP_SEARCH_PATH}",
            provider_name=self.info.label,
            params={"searchString": ident, "pageNumber": "1"},
        )
        rnp_status = parse_rnp_status(rnp_html, ident)
        return OrgHistorySummary(
            org_inn=card["inn"] or ident,
            org_role="customer",
            short_name=card["name"],
            region_code=card.get("region_code"),
            period_from=period_from or "",
            period_to=period_to or "",
            tenders_total=None,
            tenders_completed=None,
            tenders_cancelled=None,
            total_volume_rub=None,
            avg_contract_rub=None,
            median_contract_rub=None,
            rnp_status=rnp_status,
            coverage="identity",
            limitations=(
                "Официальный сайт отдал карточку организации и статус в реестре "
                "недобросовестных поставщиков. Сводку объёмов и числа закупок "
                "без токена машинного обмена ЕИС сайт не считает."
            ),
            fetched_at=datetime.now(UTC),
            source_provider="eis_public",
        )

    async def get_supplier_stats(
        self,
        *,
        inn: str | None = None,
        ogrn: str | None = None,
        period_from: str | None = None,
        period_to: str | None = None,
    ) -> OrgHistorySummary:
        raise ProviderUnavailableError(
            _ANALYTICS_UNAVAILABLE,
            details={
                "provider": "eis_public",
                "capability": "supplier_stats",
                "inn": inn,
                "ogrn": ogrn,
            },
        )


def _search_params(filter_: TenderSearchFilter) -> dict[str, Any]:
    page = validate_public_search(filter_)
    per_page = f"_{filter_.limit}"
    query = filter_.query or filter_.customer_inn or ""
    params: dict[str, Any] = {
        "searchString": query,
        "morphology": "on",
        "pageNumber": str(page),
        "sortDirection": "false",
        "recordsPerPage": per_page,
        "showLotsInfoHidden": "false",
        "sortBy": "UPDATE_DATE",
        "currencyIdGeneral": "-1",
    }
    laws = {_as_str(lt) for lt in filter_.law_type}
    if not laws or "44-fz" in laws:
        params["fz44"] = "on"
    if "223-fz" in laws:
        params["fz223"] = "on"
    if "615-pp" in laws:
        params["ppRf615"] = "on"
    codes = normalize_customer_regions(filter_.regions)
    if codes:
        kladr = ",".join(f"{code}000000000" for code in codes)
        params.update(customerPlace=kladr, customerPlaceCodes=kladr)
    return params


def _search_result(
    filter_: TenderSearchFilter,
    tenders: list[Tender],
    *,
    total: int | None = None,
    next_token: str | None = None,
) -> SearchResult:
    return SearchResult(
        query_echo=filter_.model_dump(mode="json"),
        total_estimated=total,
        page_size=len(tenders),
        next_page_token=next_token,
        tenders=tenders,
        search_meta=SearchMeta(took_ms=0, source="eis_public", cache_hit=False),
    )


def _active_page(tree: HTMLParser) -> int | None:
    current = _first_text(tree, ".paginator .page__link_active")
    if current and current.isdecimal():
        return int(current)
    node = tree.css_first("#pageNumber")
    raw = node.attributes.get("value", "") if node else ""
    return int(raw) if raw.isdecimal() else None


def _search_total(tree: HTMLParser) -> int | None:
    raw = _first_text(tree, ".search-results__total")
    if not raw:
        return None
    match = re.fullmatch(r"(?:более\s+)?([0-9 ]+)\s+запис\w*", raw, re.IGNORECASE)
    return int(match.group(1).replace(" ", "")) if match else None


def _next_page(tree: HTMLParser, page: int) -> str | None:
    node = tree.css_first(".paginator-button-next[data-pagenumber]")
    token = node.attributes.get("data-pagenumber", "") if node else ""
    if _active_page(tree) not in {None, page}:
        return None
    return token if page < MAX_PAGE and token == str(page + 1) else None


def _page_tenders(tree: HTMLParser, page: int) -> list[Tender]:
    active = _active_page(tree)
    if active is not None and active < page:
        # При запросе за концом выдачи ЕИС может заново отрисовать последнюю страницу.
        return []
    if active is not None and active > page:
        raise _search_parse_error(
            "ЕИС вернула другую страницу поиска.",
            "unexpected_page", requested_page=page, returned_page=active,
        )
    tenders = _parse_search_cards(tree)
    if tenders or tree.css_first(".noRecords") or _search_total(tree) == 0:
        return tenders
    raise _search_parse_error(
        "ЕИС не вернула распознаваемую страницу результатов поиска.",
        "unknown_search_page", requested_page=page,
    )


def _filter_customer_location(
    tree: HTMLParser,
    params: dict[str, Any],
    tenders: list[Tender],
) -> list[Tender]:
    requested = params.get("customerPlace")
    if not requested:
        return tenders
    kladr = set(requested.split(","))
    for field in ("customerPlace", "customerPlaceCodes"):
        node = tree.css_first(f'input[name="{field}"]')
        returned = node.attributes.get("value", "") if node else ""
        if set(returned.split(",")) != kladr:
            raise _search_parse_error(
                "ЕИС не подтвердила выбранное местоположение заказчика.",
                "location_filter_not_confirmed",
            )
    if len(kladr) == 1:
        code = requested[:2]
        return [
            tender.model_copy(update={
                "customer": tender.customer.model_copy(update={
                    "region_code": code, "region_name": REGION_NAMES[code],
                }),
            })
            for tender in tenders
        ]
    return tenders


def _as_str(v: Any) -> str:
    if hasattr(v, "value"):
        return str(v.value)
    return str(v)


def parse_search_html(html: str) -> list[Tender]:
    """Разобрать карточки расширенного поиска ЕИС."""
    return _parse_search_cards(HTMLParser(html))


def _search_parse_error(message: str, reason: str, **positions: int) -> ParseError:
    return ParseError(
        message,
        details={"eis_search": {"reason": reason, **positions}},
    )


def _parse_search_cards(tree: HTMLParser) -> list[Tender]:
    blocks = tree.css(".registry-entry__form") or tree.css(".registry-entry__header")
    tenders: dict[str, Tender] = {}
    for position, block in enumerate(blocks, 1):
        tender = _parse_search_block(block)
        if tender is None:
            raise _search_parse_error(
                "ЕИС вернула неполную разметку извещения в результатах.",
                "invalid_notice_row", row=position, rows=len(blocks),
            )
        tenders.setdefault(tender.reg_number, tender)
    return list(tenders.values())


def _eis_date(value: str | None) -> str | None:
    """Дата в формате фильтров ЕИС (ДД.ММ.ГГГГ)."""
    if not value:
        return None
    parsed = _parse_day(value)
    if parsed is None:
        try:
            parsed = date.fromisoformat(value[:10])
        except ValueError:
            return None
    return parsed.strftime("%d.%m.%Y")


def _eis_number(value: float | None) -> str | None:
    """Число для фильтров ЕИС.

    Фильтр цены в реестре контрактов работает только с числом через точку
    (с запятой параметр молча игнорируется) — это проверено на живом ЕИС.
    """
    if value is None:
        return None
    return f"{value:.2f}"


def _status_matches(card_status: str, wanted: ContractStatus) -> bool:
    """Совпадение статуса карточки с фильтром.

    ЕИС отдаёт три статуса: «Исполнение», «Исполнение завершено»,
    «Исполнение прекращено». Причина прекращения (расторжение или
    окончание срока) в карточке реестра не указана, поэтому прекращённый
    контракт подходит под оба варианта фильтра.
    """
    text = (card_status or "").strip().casefold()
    if wanted == ContractStatus.EXECUTION:
        return text == "исполнение"
    if wanted == ContractStatus.COMPLETED:
        return text == "исполнение завершено"
    return "прекращено" in text


def _laws_for_subsystem(subsystem: str | None) -> list[LawType]:
    """Законы, соответствующие подсистеме ЕИС."""
    if subsystem == RGK:
        return [LawType.FZ_44]
    if subsystem == RD223:
        return [LawType.FZ_223]
    return [LawType.FZ_44, LawType.FZ_223]


def _notice_document_card(tender: Tender, subsystem: str | None) -> DocumentCard:
    """Извещение о закупке как документ ЕИС."""
    sub = subsystem or (PRIZ if tender.law_type == LawType.FZ_44 else RI223)
    return DocumentCard(
        subsystem=sub,
        document_type=default_document_type(sub) or "",
        document_name=_DOCUMENT_NAMES.get(sub, ""),
        reg_number=tender.reg_number,
        law_type=tender.law_type,
        title=tender.title,
        customer=tender.customer,
        supplier=tender.winner.short_name if tender.winner else None,
        supplier_inn=tender.winner.inn if tender.winner else None,
        price_rub=tender.price_initial_rub,
        status=str(tender.status),
        publish_date=tender.publish_date_only,
        url_eis=tender.url_eis,
        fetched_at=tender.fetched_at,
        source_provider=tender.source_provider,
    )


def _registry_document_card(card: ContractCard) -> DocumentCard:
    """Карточка реестра контрактов/договоров как документ ЕИС."""
    sub = RGK if card.law_type == LawType.FZ_44 else RD223
    return DocumentCard(
        subsystem=sub,
        document_type=default_document_type(sub) or "",
        document_name=_DOCUMENT_NAMES.get(sub, ""),
        reg_number=card.reg_number,
        law_type=card.law_type,
        title=card.subject,
        contract_number=card.contract_number,
        customer=card.customer,
        supplier=card.supplier,
        supplier_inn=card.supplier_inn,
        price_rub=card.price_rub,
        status=card.status,
        publish_date=card.published_date,
        signed_date=card.signed_date,
        execution_period=card.execution_period,
        updated_date=card.updated_date,
        url_eis=card.url_eis,
        fetched_at=card.fetched_at,
        source_provider=card.source_provider,
    )


#: Наименования подсистем ЕИС по-русски (для карточки документа).
_DOCUMENT_NAMES: dict[str, str] = {
    PRIZ: "Извещение о закупке 44-ФЗ",
    RI223: "Извещение о закупке 223-ФЗ",
    RGK: "Информация о заключённом контракте 44-ФЗ",
    RD223: "Договор закупки 223-ФЗ",
}


def _customer_id_org_value(href: str) -> str | None:
    """Значение `customerIdOrg` из ссылки на реестр контрактов.

    В разметке ЕИС амперсанды экранированы (`&amp;`), а пробелы в
    наименовании заказчика — плюсами, поэтому значение вырезается напрямую
    и разэкранируется.
    """
    marker = "customerIdOrg="
    index = href.find(marker)
    if index == -1:
        return None
    tail = href[index + len(marker) :]
    for separator in ("&amp;", "&"):
        cut = tail.find(separator)
        if cut != -1:
            tail = tail[:cut]
            break
    value = unquote(tail.replace("+", " ")).strip()
    return value or None


def _contract_search_params(
    *,
    law: LawType,
    search: str,
    page: int,
    limit: int,
    region: str | None,
    price_min: float | None,
    price_max: float | None,
    contract_date_from: str | None,
    contract_date_to: str | None,
    publish_date_from: str | None,
    publish_date_to: str | None,
    status: list[ContractStatus] | None,
    customer_id_org: str | None = None,
) -> dict[str, Any]:
    """Параметры запроса к реестру контрактов ЕИС.

    У 44-ФЗ и 223-ФЗ фильтры называются по-разному, поэтому словари
    строятся раздельно.
    """
    params: dict[str, Any] = {
        "searchString": search,
        "morphology": "on",
        "pageNumber": str(max(1, page)),
        "recordsPerPage": f"_{max(1, min(50, limit))}",
        "sortBy": "UPDATE_DATE",
        "sortDirection": "false",
    }
    if law == LawType.FZ_44:
        params["fz44"] = "on"
        params["showLotsInfoHidden"] = "false"
        if customer_id_org:
            params["customerIdOrg"] = customer_id_org
            params["searchString"] = ""
        if region:
            kladr = ",".join(f"{code}000000000" for code in _region_codes(region))
            params["customerPlace"] = kladr
            params["customerPlaceCodes"] = kladr
        if price_min is not None:
            params["contractPriceFrom"] = _eis_number(price_min)
        if price_max is not None:
            params["contractPriceTo"] = _eis_number(price_max)
        if contract_date_from:
            params["contractDateFrom"] = _eis_date(contract_date_from)
        if contract_date_to:
            params["contractDateTo"] = _eis_date(contract_date_to)
        prefix = "contractStageList"
    else:
        if price_min is not None:
            params["priceFrom"] = _eis_number(price_min)
        if price_max is not None:
            params["priceTo"] = _eis_number(price_max)
        if contract_date_from:
            params["contract223DateFrom"] = _eis_date(contract_date_from)
        if contract_date_to:
            params["contract223DateTo"] = _eis_date(contract_date_to)
        prefix = "statuses"
    if publish_date_from:
        params["publishDateFrom"] = _eis_date(publish_date_from)
    if publish_date_to:
        params["publishDateTo"] = _eis_date(publish_date_to)
    for wanted in status or []:
        index = CONTRACT_STATUS_ORDER.index(wanted)
        params[f"{prefix}_{index}"] = "on"
    return params


def _region_codes(region: str) -> list[str]:
    """Коды регионов КЛАДР из строки «66,77»."""
    return [code.strip().zfill(2) for code in str(region).split(",") if code.strip()]


def parse_contracts_html(html: str, *, law_type: LawType = LawType.FZ_44) -> list[ContractCard]:
    """Разобрать карточки реестра контрактов (44-ФЗ) или договоров (223-ФЗ).

    Разметка та же, что у извещений: блок `registry-entry__form`, внутри —
    `registry-entry__header-mid__number` (реестровый номер), блоки
    «Заказчик»/«Контракт»/«Номер договора», блок цены и блоки дат.
    """
    tree = HTMLParser(html)
    cards: list[ContractCard] = []
    for block in tree.css(".registry-entry__form"):
        card = _parse_contract_block(block, law_type=law_type)
        if card is not None:
            cards.append(card)
    return cards


def _parse_contract_block(block: Node, *, law_type: LawType) -> ContractCard | None:
    link = block.css_first(".registry-entry__header-mid__number a")
    if link is None:
        return None
    href = link.attributes.get("href", "")
    reg_number = _collapse(link.text() or "")
    match = re.search(r"reestrNumber=(\d+)", href)
    if match is not None:
        reg_number = match.group(1)
    reg_number = re.sub(r"^№\s*", "", reg_number).strip()
    if not reg_number:
        return None

    customer = _customer_from_contract_block(block)
    contract_number = None
    subject = ""
    for row in block.css(".registry-entry__body-block"):
        label = _collapse(_first_text(row, ".registry-entry__body-title") or "").lower()
        value = _collapse(
            _first_text(row, ".registry-entry__body-value")
            or _first_text(row, ".registry-entry__body-href")
            or ""
        )
        if label in ("контракт", "номер договора"):
            contract_number = re.sub(r"^№\s*", "", value).strip() or None
    objects = block.css_first(".lots-wrap-content__body__val")
    if objects is not None:
        subject = _collapse(objects.text() or "")

    price = _parse_price(_first_text(block, ".price-block__value") or "")
    status = _collapse(_first_text(block, ".registry-entry__header-mid__title") or "")
    signed = _data_block_value(block, "заключение контракта") or _data_block_value(
        block, "заключение договора"
    )
    execution = _data_block_value(block, "срок исполнения")
    published = _data_block_value(block, "размещено")
    updated = _data_block_value(block, "обновлено")
    return ContractCard(
        reg_number=reg_number,
        law_type=law_type,
        contract_number=contract_number,
        subject=subject,
        customer=customer,
        price_rub=price,
        status=status,
        signed_date=_parse_day(signed),
        execution_period=execution,
        published_date=_parse_day(published),
        updated_date=_parse_day(updated),
        url_eis=f"{_EIS_BASE}{href}" if href.startswith("/") else href,
        fetched_at=datetime.now(UTC),
        source_provider="eis_public",
    )


def _customer_from_contract_block(block: Node) -> Customer:
    """Заказчик контракта: блок «Заказчик» со ссылкой на организацию."""
    for row in block.css(".registry-entry__body-block"):
        label = _collapse(_first_text(row, ".registry-entry__body-title") or "").lower()
        if label != "заказчик":
            continue
        link = row.css_first(".registry-entry__body-href a")
        href = link.attributes.get("href", "") if link else ""
        params = parse_qs(urlsplit(href).query)
        name = _collapse(link.text() or "") if link else ""
        return Customer(
            inn=params.get("inn", [""])[0],
            short_name=name or "—",
        )
    return Customer(inn="", short_name="—")


def _data_block_value(block: Node, title: str) -> str | None:
    """Значение блока дат по его подписи («Заключение контракта»).

    В разметке ЕИС внутри одного `data-block` идут пары
    `data-block__title` → `data-block__value`, поэтому значение — следующий
    сосед заголовка.
    """
    for node in block.css(".data-block"):
        titles = node.css(".data-block__title")
        values = node.css(".data-block__value")
        for index, title_node in enumerate(titles):
            if _collapse(title_node.text() or "").casefold() != title.casefold():
                continue
            if index < len(values):
                return _collapse(values[index].text() or "")
    return None


def _parse_day(value: str | None) -> date | None:
    """Дата ЕИС в формате ДД.ММ.ГГГГ."""
    if not value:
        return None
    match = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", value)
    if match is None:
        return None
    day, month, year = (int(part) for part in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_contracts_html_legacy() -> None:  # pragma: no cover — заглушка совместимости
    return None


def _customer_from_card(block: Node) -> Customer:
    rows = block.css(".registry-entry__body-block")
    for labels in _CUSTOMER_LABELS:
        for row in rows:
            label = _collapse(_first_text(row, ".registry-entry__body-title") or "").lower()
            if label not in labels:
                continue
            link = row.css_first(".registry-entry__body-href a")
            name = _first_text(row, ".registry-entry__body-href") or _first_text(
                row, ".registry-entry__body-value"
            )
            href = link.attributes.get("href", "") if link else ""
            params = parse_qs(urlsplit(href).query)
            return Customer(
                inn=params.get("inn", [""])[0],
                ogrn=params.get("ogrn", [None])[0],
                short_name=name or "—",
            )
    return Customer(inn="", short_name="—")


def _card_date(block: Node, label: str) -> tuple[datetime | None, date | None]:
    for node in block.css(".data-block__title"):
        if _collapse(node.text()).rstrip(":") != label:
            continue
        value = node.next
        while value is not None and value.tag == "-text":
            value = value.next
        if value is None or "data-block__value" not in value.attributes.get("class", "").split():
            break
        raw = _collapse(value.text())
        for pattern, date_only in (("%d.%m.%Y", True), ("%d.%m.%Y %H:%M", False)):
            try:
                parsed = datetime.strptime(raw, pattern)
            except ValueError:
                continue
            return (None, parsed.date()) if date_only else (parsed, None)
        break
    return None, None


def _parse_search_block(block: Node) -> Tender | None:
    link = block.css_first(".registry-entry__header-mid__number a")
    if not link:
        return None
    canonical = public_eis_url(link.attributes.get("href"))
    if not canonical:
        return None
    card_url = urlsplit(canonical)
    number = parse_qs(card_url.query).get("regNumber", [""])[0]
    if not is_notice_number(number):
        return None
    header = _first_text(block, ".registry-entry__header-top__title") or ""
    law = _law_from_header(header)
    if not law or (law == LawType.FZ_223) != (len(number) == 11):
        return None
    if law == LawType.FZ_44 and card_url.path == EZT20_CARD_PATH:
        # У электронных закупок у единственного поставщика на странице поиска
        # может не быть предмета. Он находится в товарных позициях XML извещения.
        title = None
        for row in block.css(".registry-entry__body-block"):
            if _first_text(row, ".registry-entry__body-title") in {"Объект закупки", "Наименование закупки"}:
                title = _first_text(row, ".registry-entry__body-value")
                break
    else:
        title = _first_text(block, ".registry-entry__body-value")
        if not title:
            return None

    url_xml = f"{_EIS_BASE}{_VIEW_XML}?regNumber={number}"
    if law == LawType.FZ_223:
        links = [
            print_links_223(anchor.attributes.get("href"), number)
            for anchor in block.css(".registry-entry__header-top__icon a[href], a[href*='/notice223/printForm/']")
        ]
        verified = next((link_pair for link_pair in links if link_pair), None)
        canonical, url_xml = verified if verified else (canonical, None)
    published, published_day = _card_date(block, "Размещено")
    deadline, deadline_day = _card_date(block, "Окончание подачи заявок")
    return Tender(
        reg_number=number,
        law_type=law,
        title=title or "",
        customer=_customer_from_card(block),
        price_initial_rub=_parse_price(_first_text(block, ".price-block__value") or _first_text(block, ".price-block") or ""),
        platform=Platform.OTHER,
        status=_status_from_ru(_first_text(block, ".registry-entry__header-mid__title") or ""),
        publish_date=published,
        publish_date_only=published_day,
        applications_deadline=deadline,
        applications_deadline_date=deadline_day,
        url_eis=canonical,
        url_xml=url_xml,
        fetched_at=datetime.now(UTC),
        source_provider="eis_public",
    )


def parse_org_html(html: str, ident: str) -> dict[str, str | None] | None:
    """Карточка организации из реестра ЕИС. None — организация не найдена."""
    if _NO_RECORDS_RE.search(html) and ident not in html:
        return None
    blocks = re.split(r'class="registry-entry__header"', html)
    ident_digits = re.sub(r"\D", "", ident)
    for block in blocks[1:]:
        if ident_digits and ident_digits not in block:
            continue
        tree = HTMLParser(f"<div {block}")
        name = _first_text(tree, ".registry-entry__header-mid__number a") or _first_text(
            tree, ".registry-entry__header-mid__number"
        )
        fields = _labeled_values(tree)
        inn = fields.get("ИНН") or (ident_digits if len(ident_digits) in {10, 12} else "")
        if not name and not inn:
            continue
        address = fields.get("Местонахождение")
        return {
            "name": _collapse(name or "—"),
            "inn": inn,
            "ogrn": fields.get("ОГРН"),
            "address": address,
            "region_code": _region_from_address(address),
        }
    if ident_digits and ident_digits in html:
        # Страница открылась и содержит ИНН, но разметку не разобрали.
        return None
    return None


def parse_rnp_status(html: str, ident: str) -> str:
    """clean / in_rnp / unknown по HTML реестра недобросовестных."""
    ident_digits = re.sub(r"\D", "", ident)
    if _NO_RECORDS_RE.search(html):
        return "clean"
    if ident_digits and ident_digits in html and 'class="registry-entry' in html:
        return "in_rnp"
    if ident_digits and ident_digits not in html:
        return "clean"
    return "unknown"


def _labeled_values(tree: HTMLParser) -> dict[str, str]:
    out: dict[str, str] = {}
    for node in tree.css(".registry-entry__body-block"):
        title = _collapse(node.css_first(".registry-entry__body-title").text() if node.css_first(".registry-entry__body-title") else "")
        value = _collapse(node.css_first(".registry-entry__body-value").text() if node.css_first(".registry-entry__body-value") else "")
        if title and value:
            out[title] = value
    return out


def _first_text(tree: HTMLParser | Node, selector: str) -> str | None:
    node = tree.css_first(selector)
    if node is None:
        return None
    text = _collapse(node.text())
    return text or None


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _law_from_header(header: str) -> LawType | None:
    if "223" in header:
        return LawType.FZ_223
    if "615" in header:
        return LawType.PP_615
    if "44" in header:
        return LawType.FZ_44
    return None


def _status_from_ru(raw: str) -> TenderStatus:
    s = raw.casefold().replace("ё", "е")
    if "отмен" in s:
        return TenderStatus.CANCELLED
    if "определение поставщика завершено" in s or "закупка завершена" in s or s == "завершена":
        return TenderStatus.COMPLETED
    if "работа комисс" in s or "рассмотрение заявок" in s or "подведение итогов" in s:
        return TenderStatus.IN_PROGRESS
    if "подача заявок завершен" in s or "прием заявок завершен" in s:
        return TenderStatus.APPLICATIONS_CLOSED
    if "подача заявок" in s or "прием заявок" in s:
        return TenderStatus.APPLICATIONS_OPEN
    if "размещен" in s:
        return TenderStatus.PUBLISHED
    return TenderStatus.UNKNOWN


def _parse_price(raw: str) -> Decimal | None:
    m = _PRICE_RE.search(raw.replace("\u00a0", " "))
    if not m:
        return None
    num = m.group(1).replace(" ", "").replace(",", ".")
    try:
        return Decimal(num)
    except (InvalidOperation, ValueError):
        return None


def _region_from_address(address: str | None) -> str | None:
    if not address:
        return None
    if "МОСКВА" in address.upper():
        return "77"
    if "САНКТ-ПЕТЕРБУРГ" in address.upper() or "САНКТ ПЕТЕРБУРГ" in address.upper():
        return "78"
    return None


__all__ = [
    "EisPublicProvider",
    "parse_org_html",
    "parse_rnp_status",
    "parse_search_html",
]
