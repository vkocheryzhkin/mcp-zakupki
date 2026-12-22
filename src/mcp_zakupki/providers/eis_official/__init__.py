"""Провайдер официального машинного обмена ЕИС (SOAP).

Канал: сервис отдачи документов ЕИС (GetDocsMIS, `int44.zakupki.gov.ru`).
Схемы — ЕИС 17.0 итерация 2 и 223-ФЗ 16.3 (см. `versions.py`).

Что даёт канал по сравнению с публичным сайтом:

* машинные сведения вместо разбора HTML — с 44-ФЗ и 223-ФЗ;
* реестр контрактов и договоров → честная сводка по заказчику/поставщику
  (объёмы, средние, помесячно), которой на сайте нет;
* выборка по ИКЗ, ОКПД2, КБК, ИНН заказчика или поставщика.

Ограничения канала (они же — ограничения ЕИС):

* нет полнотекстового поиска и нет постраничной выдачи;
* период отбора — месяц или конкретная дата;
* запрос выполняется от лица системы отправителя: нужны токен организации
  и код системы, зарегистрированный в ЕИС вместе с сертификатом.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from ...config import AppConfig
from ...errors import NotFoundError, ProviderUnavailableError, ValidationError
from ...schemas import (
    DocumentCard,
    DocumentSearchFilter,
    LawType,
    OrgHistorySummary,
    SearchMeta,
    SearchResult,
    Tender,
    TenderSearchFilter,
)
from ..base import BaseProvider, ProviderCapability, ProviderInfo
from . import archives, mapping
from . import requests as req
from .mapping import ContractFacts, parse_documents
from .soap import EisSoapClient, ZeepNotInstalledError
from .subsystems import (
    PRIZ,
    RD223,
    RGK,
    RI223,
    SUBSYSTEM_TITLES,
    SUBSYSTEMS,
    default_document_type,
    document_types,
    operations,
)
from .versions import SCHEMA_VERSION_LABEL

logger = logging.getLogger(__name__)

#: Наименования подсистем ЕИС по-русски (для карточки документа).
_DOCUMENT_NAMES: dict[str, str] = {
    PRIZ: "Извещение о закупке 44-ФЗ",
    RI223: "Извещение о закупке 223-ФЗ",
    RGK: "Информация о заключённом контракте 44-ФЗ",
    RD223: "Договор закупки 223-ФЗ",
}

#: Максимум месяцев, за которые за один вызов тянем контракты.
MAX_MONTHS = 24
#: Максимум документов, разбираемых из одного архива.
MAX_DOCUMENTS = 500
#: Максимум запросов архивов за один вызов (регион × день × закон).
MAX_ARCHIVE_REQUESTS = 30

#: Максимум месяцев, за которые за один вызов тянем контракты.
MAX_MONTHS = 24
#: Максимум документов, разбираемых из одного архива.
MAX_DOCUMENTS = 500


def _get(obj: Any, name: str, default: Any = None) -> Any:
    """Значение поля SOAP-ответа: zeep-объект, dict или None."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    value = getattr(obj, name, default)
    return value


def _iter(value: Any) -> Iterable[Any]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        return value
    return (value,)


def _collect_archive_urls(node: Any) -> list[str]:
    """Найти все ссылки на архивы в ответе ЕИС (любая вложенность)."""
    urls: list[str] = []

    def take(value: Any) -> bool:
        """Забрать ссылку (или список ссылок) из значения archiveUrl."""
        if isinstance(value, str) and value:
            urls.append(value)
            return True
        if isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str) and item:
                    urls.append(item)
            return True
        return False

    def walk(current: Any) -> None:
        if current is None or isinstance(current, str):
            return
        if isinstance(current, dict):
            for key, value in current.items():
                if key == "archiveUrl" and take(value):
                    continue
                walk(value)
            return
        if isinstance(current, (list, tuple)):
            for item in current:
                walk(item)
            return
        values = getattr(current, "_value_", None)
        if isinstance(values, dict):
            for key, value in values.items():
                if key == "archiveUrl" and take(value):
                    continue
                walk(value)
            return
        url = getattr(current, "archiveUrl", None)
        if take(url):
            return
        for attribute in (
            "dataInfo",
            "archiveInfo",
            "orgzanizations44DocsInfo",
            "orgzanization44Info",
            "orgzanizations223DocsInfo",
            "orgzanization223Info",
            "nsiArchiveInfo",
        ):
            walk(getattr(current, attribute, None))

    walk(node)
    seen: set[str] = set()
    out: list[str] = []
    for url in urls:
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


class EisOfficialProvider(BaseProvider):
    """Официальный машинный обмен ЕИС (SOAP GetDocsMIS)."""

    def __init__(
        self,
        config: AppConfig,
        *,
        client: EisSoapClient | None = None,
    ) -> None:
        self._config = config
        self._client = client or EisSoapClient(config)

    @property
    def info(self) -> ProviderInfo:
        return ProviderInfo(
            name="eis_official",
            label=f"ЕИС, машинный обмен (SOAP, схемы {SCHEMA_VERSION_LABEL})",
            capabilities=ProviderCapability.SEARCH
            | ProviderCapability.TENDER_DETAILS
            | ProviderCapability.CUSTOMER_HISTORY
            | ProviderCapability.SUPPLIER_STATS
            | ProviderCapability.DOCUMENTS,
            requires_auth=True,
        )

    @property
    def is_configured(self) -> bool:
        providers = self._config.providers
        if self._client.uses_token:
            # Канал физлица/ИП: нужен только текстовый токен.
            return bool(providers.eis_token)
        return bool(providers.eis_token and providers.eis_sender)

    def catalog(self) -> dict[str, Any]:
        """Каталог возможностей провайдера в терминах ЕИС.

        Отдаётся в `ping`, чтобы агент видел, какие операции сервиса отдачи
        документов доступны в текущем канале, по каким подсистемам и с
        какими параметрами отбора.
        """
        channel = "token" if self._client.uses_token else "system"
        return {
            "provider": "eis_official",
            "channel": channel,
            "operations": operations(channel),
            "subsystems": [
                {
                    "code": code,
                    "title": SUBSYSTEM_TITLES[code],
                    "document_types": list(document_types(code)),
                    "default_document_type": default_document_type(code),
                }
                for code in SUBSYSTEMS
            ],
            "schema_version": SCHEMA_VERSION_LABEL,
        }

    async def aclose(self) -> None:
        self._client.close()

    # ---- capabilities ----------------------------------------------------

    async def search_tenders(self, filter_: TenderSearchFilter) -> SearchResult:
        """Поиск закупок в ЕИС.

        Канал токена (`getDocsIP`): отбор идёт по региону заказчика и дате
        размещения, документы приходят архивом за регион-день, а ключевые
        слова и прочие фильтры применяются локально.

        Канал интегратора (`getDocsMIS`): отбор по ИНН, ИКЗ, КБК и ОКПД2.
        """
        if self._client.uses_token:
            return await self._search_by_region(filter_)
        return await self._search_by_attributes(filter_)

    async def _search_by_attributes(self, filter_: TenderSearchFilter) -> SearchResult:
        """Канал интегратора: отбор по ИНН, ИКЗ, КБК и ОКПД2."""
        if filter_.regions:
            raise ValidationError(
                "Канал интегратора не поддерживает фильтр по регионам: "
                "отбор идёт по ИНН, ИКЗ, КБК и ОКПД2.",
                details={"unsupported_filters": ["regions"]},
            )
        if filter_.customer_ogrn:
            raise ValidationError(
                "Машинный обмен ЕИС принимает ИНН, а не ОГРН.",
                details={"unsupported_filters": ["customer_ogrn"]},
            )
        if filter_.okpd2_codes and filter_.ktru_codes:
            raise ValidationError(
                "ЕИС просит выбрать один классификатор: ОКПД2 или КТРУ.",
                details={"fields": ["okpd2_codes", "ktru_codes"]},
            )
        if filter_.price_min_rub is not None or filter_.price_max_rub is not None:
            raise ValidationError(
                "Машинный обмен ЕИС не поддерживает фильтр по цене.",
                details={"unsupported_filters": ["price_min_rub", "price_max_rub"]},
            )

        query = (filter_.query or "").strip()
        if query and not _is_reg_number(query):
            raise ValidationError(
                "Машинный обмен ЕИС не умеет полнотекстовый поиск. "
                "Укажите ИНН заказчика/поставщика или реестровый номер закупки.",
                details={"field": "query", "value": query},
            )

        if query and _is_reg_number(query):
            tender = await self.get_tender(query)
            return SearchResult(
                query_echo=filter_.model_dump(mode="json"),
                total_estimated=1,
                page_size=1,
                next_page_token=None,
                tenders=[tender],
                search_meta=SearchMeta(took_ms=0, source="eis_official", cache_hit=False),
            )

        if not filter_.customer_inn:
            raise ValidationError(
                "Машинный обмен ЕИС ищет по ИНН заказчика или поставщика. "
                "Укажите customer_inn.",
                details={"field": "customer_inn"},
            )

        facts = await self._contracts(
            customer_inn=filter_.customer_inn,
            law_type=filter_.law_type,
            period_from=filter_.publish_date_from,
            period_to=filter_.publish_date_to,
        )
        tenders = [_tender_from_contract(f) for f in facts]
        return SearchResult(
            query_echo=filter_.model_dump(mode="json"),
            total_estimated=len(tenders),
            page_size=len(tenders),
            next_page_token=None,
            tenders=tenders,
            search_meta=SearchMeta(took_ms=0, source="eis_official", cache_hit=False),
        )

    async def _search_by_region(self, filter_: TenderSearchFilter) -> SearchResult:
        """Канал токена: отбор по региону заказчика и дате размещения.

        ЕИС отдаёт архив за регион-день, поэтому ключевые слова, заказчик,
        цена и прочие фильтры применяются к полученным документам локально.
        """
        regions = [normalize_region(r) for r in filter_.regions]
        if not regions:
            raise ValidationError(
                "Каналу токена нужен регион заказчика: ЕИС отдаёт архивы по "
                "региону и дате. Укажите regions (например ['66']).",
                details={"field": "regions"},
            )
        if filter_.customer_ogrn:
            raise ValidationError(
                "Канал токена принимает ИНН, а не ОГРН.",
                details={"unsupported_filters": ["customer_ogrn"]},
            )
        days = _days_of(filter_.publish_date_from, filter_.publish_date_to)
        laws = filter_.law_type or [LawType.FZ_44, LawType.FZ_223]

        tenders: list[Tender] = []
        seen: set[str] = set()
        requests_made = 0
        for law in laws:
            subsystem = req.SUBSYSTEM_RI_223 if law == LawType.FZ_223 else req.SUBSYSTEM_PRIZ_44
            document = req.DOCUMENT_TYPE_223 if law == LawType.FZ_223 else req.DOCUMENT_TYPE_44
            for region in regions:
                for day in days:
                    if requests_made >= MAX_ARCHIVE_REQUESTS:
                        break
                    requests_made += 1
                    for tender in await self._notices_for_region_day(
                        region=region,
                        day=day,
                        subsystem=subsystem,
                        document=document,
                    ):
                        if tender.reg_number in seen:
                            continue
                        if not _matches_filter(tender, filter_):
                            continue
                        seen.add(tender.reg_number)
                        tenders.append(tender)
        page = self._paginate(tenders, filter_)
        return SearchResult(
            query_echo=filter_.model_dump(mode="json"),
            total_estimated=len(tenders),
            page_size=len(page),
            next_page_token=None,
            tenders=page,
            search_meta=SearchMeta(took_ms=0, source="eis_official", cache_hit=False),
        )

    async def _notices_for_region_day(
        self,
        *,
        region: str,
        day: str,
        subsystem: str,
        document: str,
    ) -> list[Tender]:
        """Забрать архив ЕИС за регион и день и разобрать извещения."""
        request = req.build_ip_get_docs_by_org_region(
            org_region=region,
            exact_date=day,
            subsystem_type=subsystem,
            document_type=document,
            mode=self._mode,
        )
        response = await self._call("getDocsByOrgRegion", request)
        self._raise_on_error(response)
        tenders: list[Tender] = []
        for url in self._archive_urls(response):
            files = await self._archive_files(url)
            for kind, parsed in parse_documents(files):
                if kind in ("notice44", "notice223"):
                    tenders.append(parsed)
        return tenders

    def _paginate(self, tenders: list[Tender], filter_: TenderSearchFilter) -> list[Tender]:
        """Страница результата по номеру страницы (ЕИС отдаёт всё сразу)."""
        page = int(filter_.next_page_token or 1)
        size = max(1, min(100, filter_.limit))
        start = (page - 1) * size
        return tenders[start : start + size]

    async def get_tender(
        self,
        reg_number: str,
        *,
        include_documents: bool = True,
        include_protocols: bool = False,
    ) -> Tender:
        """Карточка закупки из архива ЕИС по реестровому номеру."""
        if not _is_reg_number(reg_number):
            raise ValidationError(
                "Номер извещения должен содержать 11 или 19–21 цифру.",
                details={"reg_number": reg_number},
            )
        law = LawType.FZ_223 if len(reg_number) == 11 else LawType.FZ_44
        if self._client.uses_token:
            request = req.build_ip_get_docs_by_reestr_number(
                reestr_number=reg_number,
                subsystem_type=(
                    req.SUBSYSTEM_RI_223 if law == LawType.FZ_223 else req.SUBSYSTEM_PRIZ_44
                ),
                mode=self._mode,
            )
            response = await self._call("getDocsByReestrNumber", request)
        else:
            request = req.build_get_public_docs_by_reg_number(
                self._sender,
                reg_number=reg_number,
                law=law.value,
                mode=self._mode,
            )
            response = await self._call("getPublicDocsByReestrNumber", request)
        self._raise_on_error(response)
        archives_urls = self._archive_urls(response)
        if not archives_urls:
            raise NotFoundError(
                f"Извещение {reg_number} не найдено в ЕИС.",
                details={"reg_number": reg_number, "provider": "eis_official"},
            )
        for url in archives_urls:
            files = await self._archive_files(url)
            for kind, parsed in parse_documents(files):
                if kind in ("notice44", "notice223"):
                    if parsed.reg_number and parsed.reg_number != reg_number:
                        continue
                    if include_documents:
                        parsed.documents = mapping.documents_from_tender(
                            parsed, list(files.values())
                        )
                    return parsed
        raise NotFoundError(
            f"ЕИС вернула архив без извещения {reg_number}.",
            details={"reg_number": reg_number, "provider": "eis_official"},
        )

    async def get_customer_history(
        self,
        *,
        inn: str | None = None,
        ogrn: str | None = None,
        period_from: str | None = None,
        period_to: str | None = None,
    ) -> OrgHistorySummary:
        """Сводка по заказчику.

        Канал интегратора — реестр контрактов ЕИС. Канал токена отдаёт
        извещения, а не контракты, поэтому сводка строится по найденным
        закупкам заказчика и помечается ограничением.
        """
        ident = inn or ogrn
        if not ident:
            raise ValidationError(
                "Для карточки заказчика нужен ИНН.",
                details={"provider": "eis_official"},
            )
        if self._client.uses_token:
            return await self._summary_from_notices(
                role="customer",
                ident=ident,
                period_from=period_from,
                period_to=period_to,
                customer_inn=ident,
            )
        facts = await self._contracts(
            customer_inn=ident,
            law_type=[LawType.FZ_44, LawType.FZ_223],
            period_from=period_from,
            period_to=period_to,
        )
        return _summary_from_contracts(
            facts,
            role="customer",
            ident=ident,
            period_from=period_from,
            period_to=period_to,
        )

    async def get_supplier_stats(
        self,
        *,
        inn: str | None = None,
        ogrn: str | None = None,
        period_from: str | None = None,
        period_to: str | None = None,
    ) -> OrgHistorySummary:
        """Сводка по поставщику.

        Канал интегратора — реестр контрактов ЕИС. Канал токена отдаёт
        извещения, а не контракты, поэтому сводка строится по найденным
        закупкам и помечается ограничением.
        """
        ident = inn or ogrn
        if not ident:
            raise ValidationError(
                "Для сводки по поставщику нужен ИНН.",
                details={"provider": "eis_official"},
            )
        if self._client.uses_token:
            return await self._summary_from_notices(
                role="supplier",
                ident=ident,
                period_from=period_from,
                period_to=period_to,
            )
        facts = await self._contracts(
            supplier_inn=ident,
            law_type=[LawType.FZ_44, LawType.FZ_223],
            period_from=period_from,
            period_to=period_to,
        )
        return _summary_from_contracts(
            facts,
            role="supplier",
            ident=ident,
            period_from=period_from,
            period_to=period_to,
        )

    # ---- internals -------------------------------------------------------

    @property
    def _sender(self) -> str:
        sender = self._config.providers.eis_sender
        if not sender:
            raise ProviderUnavailableError(
                "Не задан код системы отправителя (MCP_ZAKUPKI_EIS_SENDER). "
                "ЕИС сверяет его с сертификатом внешней системы.",
                details={"provider": "eis_official"},
            )
        return sender

    @property
    def _mode(self) -> str:
        return self._config.providers.eis_mode or req.MODE_PROD

    async def _call(self, operation: str, request: dict[str, Any]) -> Any:
        try:
            return await self._client.call(operation, request)
        except ZeepNotInstalledError as exc:
            raise ProviderUnavailableError(
                str(exc),
                details={"provider": "eis_official", "operation": operation},
            ) from exc

    def _raise_on_error(self, response: Any) -> None:
        """Ошибка ЕИС приходит в `dataInfo/errorInfo`."""
        error = _get(response, "errorInfo")
        if error is None:
            data_info = _get(response, "dataInfo")
            error = _get(data_info, "errorInfo")
        if error is None:
            return
        code = _get(error, "code") or ""
        message = _get(error, "message") or "ЕИС вернула ошибку."
        raise ProviderUnavailableError(
            f"ЕИС: {message}",
            details={"provider": "eis_official", "code": str(code)},
        )

    def _archive_urls(self, response: Any) -> list[str]:
        """Ссылки на архивы из ответа ЕИС.

        Раскладка различается по каналам: в `getDocsIP` это
        `dataInfo/archiveUrl`, в `getDocsMIS` — `dataInfo/archiveInfo/archiveUrl`
        (и вариант с обёрткой по организациям). Поэтому ищем рекурсивно.
        """
        return _collect_archive_urls(response)

    async def _archive_files(self, url: str, *, required: bool = True) -> dict[str, bytes] | None:
        """Скачать и распаковать архив ЕИС.

        `required=False` — архив не отдался: возвращаем None, чтобы вызов
        продолжился с других архивов. Один недоступный архив не должен
        обрывать поиск целиком.
        """
        try:
            payload = await archives.download_archive(
                self._config,
                url,
                headers=self._client.archive_headers(),
            )
        except NotFoundError:
            if required:
                raise
            logger.warning("Архив ЕИС не отдался, пропускаем: %s", url)
            return None
        return archives.extract_xml_members(payload)

    async def _summary_from_notices(
        self,
        *,
        role: str,
        ident: str,
        period_from: str | None,
        period_to: str | None,
        customer_inn: str | None = None,
    ) -> OrgHistorySummary:
        """Сводка по извещениям (канал токена отдаёт извещения, не контракты)."""
        filter_ = TenderSearchFilter(
            law_type=[LawType.FZ_44, LawType.FZ_223],
            customer_inn=customer_inn,
            publish_date_from=period_from,
            publish_date_to=period_to,
            limit=100,
        )
        result = await self._search_by_region(filter_)
        tenders = result.tenders
        prices = [t.price_initial_rub for t in tenders if t.price_initial_rub is not None]
        total = sum(prices, Decimal("0")) if prices else None
        average = (total / len(prices)) if prices else None
        return OrgHistorySummary(
            org_inn=ident,
            org_role=role,  # type: ignore[arg-type]
            short_name=tenders[0].customer.short_name if tenders else None,
            period_from=period_from or "",
            period_to=period_to or "",
            tenders_total=len(tenders),
            total_volume_rub=total,
            avg_contract_rub=average,
            median_contract_rub=_median(prices),
            rnp_status="unknown",
            coverage="identity",
            limitations=(
                "Сводка собрана по извещениям о закупке, а не по реестру "
                "контрактов: канал доступа по токену физического лица "
                "отдаёт размещённые извещения. Суммы — начальная (максимальная) "
                "цена закупки, а не факт исполнения контракта."
            ),
            fetched_at=datetime.now(UTC),
            source_provider="eis_official",
        )

    async def search_documents(
        self,
        filter_: DocumentSearchFilter,
    ) -> list[DocumentCard]:
        """Документы ЕИС из машинного канала — в терминах ЕИС.

        Отбор ведётся теми же операциями, что и в схеме `getDocsIP`:

        * `getDocsByReestrNumber` — по реестровому номеру; регион не нужен;
        * `getDocsByOrgRegion` — по региону заказчика и дате размещения;
          регион — двузначный код КЛАДР (тип `orgRegionKladrType`),
          тип документа обязателен, иначе ЕИС отвечает кодом 28.
        """
        if not self._client.uses_token:
            raise ValidationError(
                "Канал system (getDocsMIS) отдаёт сводки по контрактам, "
                "а не пооперационную выдачу документов. Для поиска документов "
                "используйте канал token (MCP_ZAKUPKI_EIS_CHANNEL=token).",
                details={"provider": "eis_official", "channel": "system"},
            )
        subsystem = filter_.subsystem
        if subsystem and subsystem not in SUBSYSTEMS:
            raise ValidationError(
                f"Неизвестная подсистема ЕИС {subsystem!r}. Доступны: "
                f"{', '.join(SUBSYSTEMS)}.",
                details={"field": "subsystem", "value": subsystem},
            )
        subsystems = _subsystems_for(subsystem, filter_.law_type)
        document_type = filter_.document_type or _default_document_type(subsystems)

        cards: list[DocumentCard] = []
        seen: set[str] = set()

        if filter_.reg_number:
            for sub in subsystems:
                found = await self._documents_by_reg_number(
                    filter_.reg_number,
                    sub,
                    document_type=document_type,
                )
                # ЕИС отдала архив по этому номеру: значит документ в нём —
                # нужный. Внутри сокращённой версии договора 223-ФЗ номер
                # может отличаться, поэтому карточку переименовываем на
                # запрошенный, а исходный сохраняем отдельно.
                for card in _renumber(found, filter_.reg_number):
                    if card.reg_number in seen:
                        continue
                    seen.add(card.reg_number)
                    cards.append(card)
        else:
            region = _region_code(filter_.region)
            if not region:
                region = await _resolve_region_by_inn(filter_.customer_inn, self._client)
            if not region:
                raise ValidationError(
                    "Машинный канал ЕИС отбирает документы по региону заказчика "
                    "и дате размещения: укажите region (двузначный код КЛАДР, "
                    "например «66») или customer_inn — тогда регион берётся из "
                    "справочника СПЗ (MCP_ZAKUPKI_EIS_SPZ_CACHE). По реестровому "
                    "номеру регион не нужен. За поиск по ИНН в публичном реестре "
                    "ЕИС укажите provider=eis_public.",
                    details={
                        "field": "region",
                        "provider": "eis_official",
                        "customer_inn": filter_.customer_inn,
                        "spz_cache": bool(
                            getattr(self._config.providers, "eis_spz_cache", "")
                        ),
                    },
                )
            days = _days_of(filter_.publish_date_from, filter_.publish_date_to)
            for sub in subsystems:
                for day in days:
                    if len(cards) >= filter_.limit * 4:
                        break
                    for card in await self._documents_for_region_day(
                        region=region,
                        day=day,
                        subsystem=sub,
                        document_type=document_type,
                    ):
                        if card.reg_number in seen:
                            continue
                        seen.add(card.reg_number)
                        cards.append(card)

        cards = _filter_documents(cards, filter_)
        start = max(0, filter_.page - 1) * max(1, filter_.limit)
        return cards[start : start + max(1, filter_.limit)]

    async def get_document(
        self,
        reg_number: str,
        *,
        subsystem: str | None = None,
        document_type: str | None = None,
    ) -> DocumentCard:
        """Карточка одного документа ЕИС по реестровому номеру."""
        if not self._client.uses_token:
            raise ValidationError(
                "Канал system (getDocsMIS) отдаёт сводки по контрактам, "
                "а не пооперационную выдачу документов.",
                details={"provider": "eis_official", "channel": "system"},
            )
        subsystems = _subsystems_for(subsystem, [])
        if not subsystems:
            subsystems = list(SUBSYSTEMS)
        for sub in subsystems:
            found = await self._documents_by_reg_number(
                reg_number,
                sub,
                document_type=document_type,
            )
            if not found:
                continue
            # Сначала документ с точным совпадением номера, иначе — тот,
            # что ЕИС отдала по этому номеру.
            exact = [card for card in found if card.reg_number == reg_number]
            chosen = exact or found
            return _renumber(chosen, reg_number)[0]
        raise NotFoundError(
            f"Документ {reg_number} не найден в ЕИС.",
            details={
                "reg_number": reg_number,
                "provider": "eis_official",
                "subsystems": subsystems,
            },
        )

    async def _documents_by_reg_number(
        self,
        reg_number: str,
        subsystem: str,
        *,
        document_type: str | None = None,
    ) -> list[DocumentCard]:
        """Документы по реестровому номеру — `getDocsByReestrNumber`."""
        request = req.build_ip_get_docs_by_reestr_number(
            reestr_number=reg_number,
            subsystem_type=subsystem,
            mode=self._mode,
        )
        response = await self._call("getDocsByReestrNumber", request)
        self._raise_on_error(response)
        cards: list[DocumentCard] = []
        for url in self._archive_urls(response):
            files = await self._archive_files(url, required=False)
            if files is None:
                continue
            for kind, parsed in parse_documents(files):
                card = _document_card(kind, parsed, subsystem)
                if card is not None:
                    cards.append(card)
        return cards

    async def _documents_for_region_day(
        self,
        *,
        region: str,
        day: str,
        subsystem: str,
        document_type: str,
    ) -> list[DocumentCard]:
        """Документы из архива ЕИС за регион и день."""
        request = req.build_ip_get_docs_by_org_region(
            org_region=region,
            exact_date=day,
            subsystem_type=subsystem,
            document_type=document_type,
            mode=self._mode,
        )
        response = await self._call("getDocsByOrgRegion", request)
        self._raise_on_error(response)
        cards: list[DocumentCard] = []
        for url in self._archive_urls(response):
            files = await self._archive_files(url, required=False)
            if files is None:
                continue
            for kind, parsed in parse_documents(files):
                card = _document_card(kind, parsed, subsystem)
                if card is not None:
                    cards.append(card)
        return cards

    async def _contracts(
        self,
        *,
        customer_inn: str | None = None,
        supplier_inn: str | None = None,
        law_type: list[LawType] | None = None,
        period_from: str | None = None,
        period_to: str | None = None,
    ) -> list[ContractFacts]:
        """Собрать контракты из реестра ЕИС по фильтрам."""
        periods = _periods(period_from, period_to)
        laws = law_type or [LawType.FZ_44]
        fz_types = []
        for law in laws:
            if law == LawType.FZ_44:
                fz_types.append(req.FZ_TYPE_44)
            elif law == LawType.FZ_223:
                fz_types.append(req.FZ_TYPE_223)
        if not fz_types:
            fz_types = [req.FZ_TYPE_44]

        facts: list[ContractFacts] = []
        seen: set[str] = set()
        for fz_type in fz_types:
            for period in periods:
                request = req.build_get_docs_particular(
                    self._sender,
                    fz_type=fz_type,
                    period=period,
                    customer_inn=customer_inn,
                    supplier_inn=supplier_inn,
                    mode=self._mode,
                )
                response = await self._call("getDocsParticular", request)
                self._raise_on_error(response)
                for url in self._archive_urls(response):
                    files = await self._archive_files(url)
                    for _kind, parsed in parse_documents(files):
                        if not isinstance(parsed, ContractFacts):
                            continue
                        key = parsed.reg_number or f"{parsed.customer_inn}:{parsed.supplier_inn}"
                        if key in seen:
                            continue
                        seen.add(key)
                        facts.append(parsed)
                    if len(facts) >= MAX_DOCUMENTS:
                        break
        return facts


# ---- helpers ---------------------------------------------------------------


def _renumber(
    cards: list[DocumentCard],
    reg_number: str,
) -> list[DocumentCard]:
    """Привести карточки к номеру, по которому их запросили.

    Внутри сокращённой версии договора закупки 223-ФЗ (`contractCutted`)
    реестровый номер отличается от номера архива: архив называется
    `contractCutted_<номер>_1_…`, а в документе стоит следующий номер.
    Поэтому карточку переименовываем на запрошенный, а номер из документа
    сохраняем в `document_reg_number`.
    """
    out: list[DocumentCard] = []
    for card in cards:
        if card.reg_number == reg_number:
            out.append(card)
            continue
        out.append(
            card.model_copy(
                update={
                    "reg_number": reg_number,
                    "document_reg_number": card.reg_number,
                }
            )
        )
    return out


def _document_card(kind: str | None, parsed: Any, subsystem: str) -> DocumentCard | None:
    """Карточка документа ЕИС из разобранного XML.

    Вид документа определяется по корню и namespace (`mapping.document_kind`),
    а подсистема — по тому, откуда пришёл архив.
    """
    if kind == "notice44":
        return _notice_card(parsed, subsystem)
    if kind == "notice223":
        return _notice_card(parsed, subsystem)
    if kind in ("contract44", "contract223") and isinstance(parsed, ContractFacts):
        return _contract_card(parsed, subsystem)
    return None


def _subsystems_for(
    subsystem: str | None,
    law_type: list[LawType] | None,
) -> list[str]:
    """Подсистемы ЕИС по запросу: явная или по закону."""
    if subsystem:
        return [subsystem]
    out: list[str] = []
    for law in law_type or []:
        if law == LawType.FZ_44:
            out.append(PRIZ)
            out.append(RGK)
        elif law == LawType.FZ_223:
            out.append(RI223)
            out.append(RD223)
    return out or list(SUBSYSTEMS)


def _default_document_type(subsystems: list[str]) -> str | None:
    """Тип документа по умолчанию для набора подсистем."""
    for sub in subsystems:
        found = default_document_type(sub)
        if found:
            return found
    return None


def _region_code(region: str | None) -> str:
    """Двузначный код региона КЛАДР для `orgRegionKladrType`."""
    if not region:
        return ""
    value = region.strip()
    if not value.isdigit():
        raise ValidationError(
            f"Код региона должен быть числом: {region!r}.",
            details={"field": "region", "value": region},
        )
    return value.zfill(2)[-2:] if len(value) > 2 else value.zfill(2)


async def _resolve_region_by_inn(inn: str | None, client: Any) -> str:
    """Регион заказчика по ИНН из справочника СПЗ (кэш НСИ)."""
    if not inn:
        return ""
    from . import spz

    return await spz.resolve_region(inn, client) or ""


def _filter_documents(
    cards: list[DocumentCard],
    filter_: DocumentSearchFilter,
) -> list[DocumentCard]:
    """Локальная фильтрация документов, полученных архивом ЕИС."""
    out = cards
    if filter_.customer_inn:
        out = [
            card
            for card in out
            if card.customer and filter_.customer_inn in (card.customer.inn or "")
        ]
    if filter_.query:
        needle = filter_.query.casefold()
        out = [
            card
            for card in out
            if needle
            in " ".join(
                part
                for part in (card.title, card.supplier, card.document_name)
                if part
            ).casefold()
        ]
    if filter_.price_min_rub is not None:
        out = [
            card
            for card in out
            if card.price_rub is not None and card.price_rub >= filter_.price_min_rub
        ]
    if filter_.price_max_rub is not None:
        out = [
            card
            for card in out
            if card.price_rub is not None and card.price_rub <= filter_.price_max_rub
        ]
    if filter_.status:
        out = [
            card
            for card in out
            if any(_status_matches(card.status, wanted) for wanted in filter_.status)
        ]
    return out


def normalize_region(code: str) -> str:
    """Код региона КЛАДР: двузначная строка ('66')."""
    value = (code or "").strip()
    if not value.isdigit():
        raise ValidationError(
            f"Код региона должен быть числом: {code!r}.",
            details={"field": "regions", "value": code},
        )
    return value.zfill(2) if len(value) == 1 else value


def _days_of(period_from: str | None, period_to: str | None) -> list[str]:
    """Дни периода для отбора архивов ЕИС (по умолчанию — сегодня)."""
    start = _parse_date(period_from) or datetime.now(UTC).date()
    end = _parse_date(period_to) or start
    if end < start:
        start, end = end, start
    days: list[str] = []
    current = start
    while current <= end and len(days) < MAX_ARCHIVE_REQUESTS:
        days.append(current.isoformat())
        current = current + timedelta(days=1)
    return days


def _matches_filter(tender: Tender, filter_: TenderSearchFilter) -> bool:
    """Локальная фильтрация документов, полученных архивом за регион-день."""
    query = (filter_.query or "").strip().casefold()
    if query and not query.isdigit():
        haystack = " ".join(
            part for part in (tender.title, tender.customer.short_name) if part
        ).casefold()
        if query not in haystack:
            return False
    if filter_.customer_inn and filter_.customer_inn not in tender.customer.inn:
        return False
    if filter_.price_min_rub is not None:
        price = tender.price_initial_rub
        if price is None or price < filter_.price_min_rub:
            return False
    if filter_.price_max_rub is not None:
        price = tender.price_initial_rub
        if price is None or price > filter_.price_max_rub:
            return False
    if filter_.okpd2_codes and not set(filter_.okpd2_codes) & set(tender.okpd2_codes):
        return False
    if filter_.ktru_codes and not set(filter_.ktru_codes) & set(tender.ktru_codes):
        return False
    if filter_.publish_date_from and tender.publish_date:
        if tender.publish_date.date().isoformat() < filter_.publish_date_from:
            return False
    if filter_.publish_date_to and tender.publish_date:
        if tender.publish_date.date().isoformat() > filter_.publish_date_to:
            return False
    if filter_.status and tender.status not in {str(s) for s in filter_.status}:
        return False
    return True


def _filter_documents(
    cards: list[DocumentCard],
    filter_: DocumentSearchFilter,
) -> list[DocumentCard]:
    """Локальная фильтрация документов, полученных архивом ЕИС."""
    out = cards
    if filter_.customer_inn:
        out = [
            card
            for card in out
            if card.customer and filter_.customer_inn in (card.customer.inn or "")
        ]
    if filter_.query:
        needle = filter_.query.casefold()
        out = [
            card
            for card in out
            if needle
            in " ".join(
                part
                for part in (card.title, card.supplier, card.document_name)
                if part
            ).casefold()
        ]
    if filter_.price_min_rub is not None:
        out = [
            card
            for card in out
            if card.price_rub is not None and card.price_rub >= filter_.price_min_rub
        ]
    if filter_.price_max_rub is not None:
        out = [
            card
            for card in out
            if card.price_rub is not None and card.price_rub <= filter_.price_max_rub
        ]
    if filter_.status:
        out = [
            card
            for card in out
            if any(_status_matches(card.status, wanted) for wanted in filter_.status)
        ]
    return out


def _filter_contracts(
    facts: list[ContractFacts],
    *,
    inn: str | None,
    reg_number: str | None,
    query: str | None,
    price_min: float | None,
    price_max: float | None,
) -> list[ContractFacts]:
    """Локальная фильтрация контрактов, полученных из архива."""
    out = facts
    if inn:
        out = [f for f in out if f.customer_inn == inn]
    if reg_number:
        out = [f for f in out if f.reg_number == reg_number]
    if query:
        needle = query.casefold()
        out = [
            f
            for f in out
            if needle in " ".join(
                part for part in (f.subject, f.customer_name, f.supplier_name) if part
            ).casefold()
        ]
    if price_min is not None:
        out = [f for f in out if f.price is not None and f.price >= price_min]
    if price_max is not None:
        out = [f for f in out if f.price is not None and f.price <= price_max]
    return out


def _contract_card(facts: ContractFacts, subsystem: str = RGK) -> DocumentCard:
    """Карточка контракта из сведений машинного канала."""
    from ...schemas import (
        CONTRACT_STAGE_CODES,
        CONTRACT_STATUS_TEXTS,
        Customer,
    )

    status = CONTRACT_STAGE_CODES.get(facts.stage_code)
    law = facts.law_type
    return DocumentCard(
        subsystem=subsystem,
        document_type=default_document_type(subsystem) or "contract",
        document_name=_DOCUMENT_NAMES.get(subsystem, ""),
        reg_number=facts.reg_number,
        law_type=law,
        title=facts.subject,
        contract_number=facts.contract_number or None,
        customer=Customer(
            inn=facts.customer_inn,
            short_name=facts.customer_name or "—",
        ),
        supplier=facts.supplier_name or None,
        supplier_inn=facts.supplier_inn or None,
        price_rub=facts.price,
        status=CONTRACT_STATUS_TEXTS.get(status, "") if status else "",
        publish_date=facts.publish_date.date() if facts.publish_date else None,
        signed_date=facts.sign_date,
        url_eis=facts.url or "",
        fetched_at=datetime.now(UTC),
        source_provider="eis_official",
    )


def _notice_card(tender: Any, subsystem: str) -> DocumentCard:
    """Извещение о закупке как документ ЕИС."""
    return DocumentCard(
        subsystem=subsystem,
        document_type=default_document_type(subsystem) or "",
        document_name=_DOCUMENT_NAMES.get(subsystem, ""),
        reg_number=tender.reg_number,
        law_type=tender.law_type,
        title=tender.title,
        customer=tender.customer,
        price_rub=tender.price_initial_rub,
        status=str(tender.status),
        publish_date=tender.publish_date_only,
        url_eis=tender.url_eis,
        fetched_at=tender.fetched_at,
        source_provider=tender.source_provider,
    )


def _status_matches(card_status: str, wanted: Any) -> bool:
    """Совпадение текста статуса карточки с фильтром статуса.

    ЕИС показывает три статуса: «Исполнение», «Исполнение завершено»,
    «Исполнение прекращено». Причина прекращения (расторжение или
    окончание срока) в карточке реестра не указана, поэтому прекращённый
    контракт подходит под оба варианта фильтра.
    """
    from ...schemas import ContractStatus

    text = (card_status or "").strip().casefold()
    if wanted == ContractStatus.EXECUTION:
        return text == "исполнение"
    if wanted == ContractStatus.COMPLETED:
        return text == "исполнение завершено"
    if wanted in (
        ContractStatus.TERMINATED_TERMINATION,
        ContractStatus.TERMINATED_EXPIRY,
    ):
        return "прекращено" in text
    return text == "аннулировано"


def _is_reg_number(value: str) -> bool:
    """Реестровый номер ЕИС: 11 цифр (223-ФЗ) или 19–21 (44-ФЗ)."""
    if not value.isdigit():
        return False
    return len(value) == 11 or 19 <= len(value) <= 21


def _periods(period_from: str | None, period_to: str | None) -> list[dict[str, Any]]:
    """Периоды отбора: помесячно (ЕИС отбирает по месяцу или по дате)."""
    start = _parse_date(period_from) or _default_period_start()
    end = _parse_date(period_to) or date(start.year, start.month, 1)
    if end < start:
        start, end = end, start
    periods: list[dict[str, Any]] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month) and len(periods) < MAX_MONTHS:
        periods.append(req.build_period(year=year, month=month))
        month += 1
        if month > 12:
            month = 1
            year += 1
    return periods or [req.build_period(year=start.year, month=start.month)]


def _default_period_start() -> date:
    today = datetime.now(UTC).date()
    return date(today.year, today.month, 1)


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _tender_from_contract(facts: ContractFacts) -> Tender:
    """Контракт реестра → карточка закупки (предмет, цена, заказчик, поставщик)."""
    law = facts.law_type
    return Tender(
        reg_number=facts.notice_reg_number or facts.reg_number,
        law_type=law,
        title=facts.subject,
        customer=_customer(facts),
        price_initial_rub=facts.price,
        publish_date=facts.publish_date,
        publish_date_only=facts.publish_date.date() if facts.publish_date else None,
        platform=None,
        okpd2_codes=facts.okpd2_codes,
        url_eis=facts.url
        or f"https://zakupki.gov.ru/epz/order/notice/zk20/view/common-info.html?regNumber={facts.notice_reg_number}",
        fetched_at=datetime.now(UTC),
        source_provider="eis_official",
    )


def _customer(facts: ContractFacts) -> Any:
    from ...schemas import Customer

    return Customer(
        inn=facts.customer_inn,
        short_name=facts.customer_name or "—",
    )


def _summary_from_contracts(
    facts: list[ContractFacts],
    *,
    role: str,
    ident: str,
    period_from: str | None,
    period_to: str | None,
) -> OrgHistorySummary:
    """Сводка по контрактам: объёмы, средние, помесячное распределение."""
    prices = [f.price for f in facts if f.price is not None]
    total = sum(prices, Decimal("0")) if prices else Decimal("0")
    average = (total / len(prices)) if prices else None
    median = _median(prices)

    monthly: dict[str, dict[str, Any]] = {}
    for fact in facts:
        if fact.sign_date is None:
            continue
        key = fact.sign_date.strftime("%Y-%m")
        bucket = monthly.setdefault(key, {"month": key, "tenders": 0, "volume_rub": Decimal("0")})
        bucket["tenders"] += 1
        if fact.price is not None:
            bucket["volume_rub"] += fact.price

    okpd2_counts: dict[str, int] = {}
    for fact in facts:
        for code in fact.okpd2_codes:
            okpd2_counts[code] = okpd2_counts.get(code, 0) + 1
    top_okpd2 = sorted(okpd2_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]

    names = {f.customer_name for f in facts if f.customer_name} or {f.supplier_name for f in facts if f.supplier_name}
    short_name = next(iter(sorted(names)), "") if names else None

    return OrgHistorySummary(
        org_inn=ident,
        org_role=role,  # type: ignore[arg-type]
        short_name=short_name,
        period_from=period_from or "",
        period_to=period_to or "",
        tenders_total=len(facts),
        tenders_completed=len(facts),
        tenders_cancelled=0,
        total_volume_rub=total if prices else None,
        avg_contract_rub=average,
        median_contract_rub=median,
        monthly_distribution=[monthly[k] for k in sorted(monthly)],
        top_okpd2=[
            {"code": code, "name": None, "count": count} for code, count in top_okpd2
        ],
        rnp_status="unknown",
        coverage="full",
        limitations=(
            "Сводка собрана по реестру контрактов ЕИС (заключённые контракты) "
            "за выбранный период. Это не все размещённые извещения и не "
            "сводка по планам закупок."
        ),
        fetched_at=datetime.now(UTC),
        source_provider="eis_official",
    )


def _median(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


__all__ = ["EisOfficialProvider"]
