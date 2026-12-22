"""Разбор документов ТФФ ЕИС (машиночитаемых форм) в модели проекта.

Два формата документов:

* **44-ФЗ** — namespace `http://zakupki.gov.ru/oos/integration/1`,
  корни `epNotificationEZK2020` (закупка), `epNotificationEZT2020` (запрос
  цены), `epNotificationEZP` (запрос предложений), `epNotificationEZakK`
  (закупка у единственного поставщика), `contract` (контракт реестра).
* **223-ФЗ** — namespace `http://zakupki.gov.ru/223fz/purchase/1`,
  корень `purchaseNotice` (извещение о закупке).

Пути элементов описаны по схемам ЕИС 17.0 итерация 2 и 223-ФЗ 16.3
(см. `versions.py`). Разбор tolerant: неизвестные или отсутствующие поля
не считаются ошибкой — документ разбирается настолько, насколько позволяет
схема конкретной версии.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from ...schemas import (
    Customer,
    Document,
    FileType,
    LawType,
    Platform,
    Tender,
    TenderStatus,
)

NS_INTEGRATION_44 = "http://zakupki.gov.ru/oos/integration/1"
NS_PRINTFORM_44 = "http://zakupki.gov.ru/oos/printform/1"
NS_EP_TYPES_44 = "http://zakupki.gov.ru/oos/EPtypes/1"
NS_EXPORT_44 = "http://zakupki.gov.ru/oos/export/1"
NS_PURCHASE_223 = "http://zakupki.gov.ru/223fz/purchase/1"
NS_CONTRACT_223 = "http://zakupki.gov.ru/223fz/contract/1"

#: Пространства имён, в которых ЕИС отдаёт документы 44-ФЗ.
NS_44_DOCUMENTS = (NS_EP_TYPES_44, NS_INTEGRATION_44, NS_PRINTFORM_44, NS_EXPORT_44)

#: Корни документов 44-ФЗ, которые считаем извещением о закупке.
NOTICE_ROOTS_44 = {
    "epNotificationEZK2020": LawType.FZ_44,
    "epNotificationEZT2020": LawType.FZ_44,
    "epNotificationEZP": LawType.FZ_44,
    "epNotificationEZakK": LawType.FZ_44,
    "epNotificationEZakA": LawType.FZ_44,
    "epNotificationEOK2020": LawType.FZ_44,
    "epNotificationEF2020": LawType.FZ_44,
}

#: Корни документов 223-ФЗ, которые считаем извещением о закупке.
NOTICE_ROOTS_223 = {
    "purchaseNotice": LawType.FZ_223,
    "purchaseNoticeOK": LawType.FZ_223,
    "purchaseNoticeZK": LawType.FZ_223,
}


def local_name(tag: str) -> str:
    """Имя элемента без префикса пространства имён."""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def namespace_of(tag: str) -> str:
    return tag[1:].split("}", 1)[0] if tag.startswith("{") else ""


def _child(el: ET.Element | None, name: str) -> ET.Element | None:
    if el is None:
        return None
    for candidate in el:
        if local_name(candidate.tag) == name:
            return candidate
    return None


def _children(el: ET.Element | None, name: str) -> list[ET.Element]:
    if el is None:
        return []
    return [c for c in el if local_name(c.tag) == name]


def _find(el: ET.Element | None, *path: str) -> ET.Element | None:
    """Найти элемент по точной цепочке локальных имён."""
    current = el
    for name in path:
        current = _child(current, name)
        if current is None:
            return None
    return current


def _deep(el: ET.Element | None, *names: str) -> ET.Element | None:
    """Первый потомок с одним из указанных локальных имён (в порядке имён)."""
    if el is None:
        return None
    for name in names:
        for candidate in el.iter():
            if candidate is el:
                continue
            if local_name(candidate.tag) == name:
                return candidate
    return None


def _text(el: ET.Element | None) -> str | None:
    if el is None or el.text is None:
        return None
    value = el.text.strip()
    return value or None


def _text_at(el: ET.Element | None, *path: str) -> str | None:
    return _text(_find(el, *path))


def _deep_text(el: ET.Element | None, *names: str) -> str | None:
    return _text(_deep(el, *names))


def _decimal(el: ET.Element | None) -> Decimal | None:
    raw = _text(el)
    if not raw:
        return None
    cleaned = raw.replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _decimal_at(el: ET.Element | None, *path: str) -> Decimal | None:
    return _decimal(_find(el, *path))


def _decimal_any(el: ET.Element | None, *paths: tuple[str, ...]) -> Decimal | None:
    """Первая подходящая цена по одному из вариантов пути."""
    for path in paths:
        value = _decimal(_find(el, *path))
        if value is not None:
            return value
    if paths and el is not None:
        return _decimal(_deep(el, paths[0][-1]))
    return None


def _datetime_any(el: ET.Element | None, *paths: tuple[str, ...]) -> datetime | None:
    """Первый подходящий момент времени по одному из вариантов пути."""
    for path in paths:
        value = _datetime_of(_text(_find(el, *path)))
        if value is not None:
            return value
    if paths and el is not None:
        return _datetime_of(_text(_deep(el, paths[0][-1])))
    return None


def _datetime_of(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _date_of(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw.strip()[:10])
    except ValueError:
        return None


def _datetime_at(el: ET.Element | None, *path: str) -> datetime | None:
    return _datetime_of(_text_at(el, *path))


def _collect_codes(el: ET.Element | None, block: str) -> list[str]:
    """Собрать коды классификаторов (ОКПД2/КТРУ) из блока объектов закупки.

    Имя блока сравнивается без учёта регистра: в 44-ФЗ это `OKPD2`/`KTRU`,
    в 223-ФЗ — `okpd2`.
    """
    codes: list[str] = []
    if el is None:
        return codes
    wanted = block.casefold()
    for node in el.iter():
        if local_name(node.tag).casefold() != wanted:
            continue
        code = _text_at(node, "code") or _text_at(node, "classifierCode")
        if code and code not in codes:
            codes.append(code)
    return codes


@dataclass
class ContractFacts:
    """Сведения о контракте (44-ФЗ или 223-ФЗ) для агрегации.

    Источники: реестр контрактов 44-ФЗ (`oos/integration/1`, корень
    `contract`) и реестр договоров 223-ФЗ (`223fz/contract/1`, корень
    `contract`).
    """

    law_type: LawType = LawType.FZ_44
    reg_number: str = ""
    contract_number: str = ""
    notice_reg_number: str = ""
    subject: str = ""
    sign_date: date | None = None
    publish_date: datetime | None = None
    price: Decimal | None = None
    customer_inn: str = ""
    customer_name: str = ""
    supplier_inn: str = ""
    supplier_name: str = ""
    stage_code: str = ""
    okpd2_codes: list[str] = field(default_factory=list)
    ktru_codes: list[str] = field(default_factory=list)
    url: str | None = None


def document_kind(root: ET.Element) -> str | None:
    """Определить вид документа по корню и namespace.

    Возвращает `notice44`, `notice223`, `contract44` или `contract223`.
    Одинаковое имя корня (`contract`) есть в обоих форматах, поэтому
    смотрим и на namespace.

    Документы 44-ФЗ приходят обёрнутыми в `export` (namespace
    `oos/export/1`) — обёртка снимается.
    """
    element = _document_root(root)
    name = local_name(element.tag)
    ns = namespace_of(element.tag)
    if ns == NS_PURCHASE_223:
        return "notice223" if name in NOTICE_ROOTS_223 else None
    if ns == NS_CONTRACT_223:
        return "contract223" if name in ("contract", "contractCutted") else None
    if ns in NS_44_DOCUMENTS:
        if name in NOTICE_ROOTS_44:
            return "notice44"
        if name == "contract":
            return "contract44"
    return None


def _document_root(root: ET.Element) -> ET.Element:
    """Снять обёртку `export` — вернуть элемент документа.

    В архиве ЕИС документы 44-ФЗ лежат внутри `<export>`: и обёртка, и
    сам документ — в namespace `oos/export/1`, поэтому различаем их по
    локальному имени.
    """
    if local_name(root.tag) != "export":
        return root
    for child in root:
        if local_name(child.tag) == "export":
            continue
        return child
    return root


def _payload_root(root: ET.Element) -> ET.Element:
    """Элемент с данными документа: снять обёртки `export` и `data`."""
    document = _document_root(root)
    data = _find(document, "data")
    if data is not None:
        return data
    return document


def _customer_from_44(data: ET.Element) -> Customer:
    """Заказчик 44-ФЗ.

    В `epNotificationEF2020` это `purchaseResponsibleInfo/responsibleOrgInfo`,
    в `epNotificationEZK2020` — `responsibleOrgInfo` прямо в корне.
    """
    org = _find_any(
        data,
        ("purchaseResponsibleInfo", "responsibleOrgInfo"),
        ("responsibleOrgInfo",),
        ("notificationInfo", "customerRequirementsInfo", "customerRequirementInfo", "customer"),
    )
    if org is None:
        org = _deep(data, "customer")
    if org is None:
        return Customer(inn="", short_name="—")
    inn = _text_at(org, "INN") or _text_at(org, "inn") or ""
    name = (
        _text_at(org, "shortName")
        or _text_at(org, "fullName")
        or _text_at(org, "name")
        or "—"
    )
    address = _text_at(org, "factAddress") or _text_at(org, "postAddress")
    contact = _find(data, "purchaseResponsibleInfo", "responsibleInfo")
    if contact is None:
        contact = _find(data, "responsibleInfo")
    return Customer(
        inn=inn,
        ogrn=_text_at(org, "OGRN") or _text_at(org, "ogrn"),
        short_name=name,
        full_name=_text_at(org, "fullName"),
        address=address,
        contact_email=_text_at(contact, "contactEMail") if contact is not None else None,
        contact_phone=_text_at(contact, "contactPhone") if contact is not None else None,
    )


def _customer_from_223(data: ET.Element) -> Customer:
    customer = _find(data, "customer")
    main = _find(customer, "mainInfo") if customer is not None else None
    if main is None:
        main = customer
    if main is None:
        return Customer(inn="", short_name="—")
    return Customer(
        inn=_text_at(main, "inn") or "",
        ogrn=_text_at(main, "ogrn"),
        short_name=_text_at(main, "shortName") or _text_at(main, "fullName") or "—",
        full_name=_text_at(main, "fullName"),
        address=_text_at(main, "legalAddress"),
        contact_email=_text_at(main, "email"),
        contact_phone=_text_at(main, "phone"),
    )


def _find_any(el: ET.Element | None, *paths: tuple[str, ...]) -> ET.Element | None:
    """Первый найденный элемент по одному из вариантов пути."""
    for path in paths:
        found = _find(el, *path)
        if found is not None:
            return found
    return None


def _text_any(el: ET.Element | None, *paths: tuple[str, ...]) -> str | None:
    """Текст первого найденного элемента; если путь не подошёл — глубокий поиск."""
    found = _find_any(el, *paths)
    if found is not None:
        return _text(found)
    if paths and el is not None:
        return _text(_deep(el, paths[0][-1]))
    return None


def parse_notice_44(root: ET.Element, *, source: str = "eis_official") -> Tender:
    """Извещение о закупке 44-ФЗ из документа ТФФ.

    Документы приходят обёрнутыми в `export`. Раскладка полей различается
    у типов документов:

    * `epNotificationEF2020` — блоки `notificationInfo/...`, заказчик в
      `purchaseResponsibleInfo/responsibleOrgInfo`;
    * `epNotificationEZK2020` — блоки лежат прямо в корне документа.

    Поэтому путь задаётся вариантами, а при несовпадении ищется глубоко.
    """
    data = _payload_root(root)
    reg_number = _text_any(
        data,
        ("commonInfo", "purchaseNumber"),
        ("purchaseNumber",),
    ) or ""
    title = _text_any(
        data,
        ("commonInfo", "purchaseObjectInfo"),
        ("purchaseObjectInfo",),
    ) or ""
    customer = _customer_from_44(data)
    price = _decimal_any(
        data,
        ("notificationInfo", "contractConditionsInfo", "maxPriceInfo", "maxPrice"),
        ("contractConditionsInfo", "maxPriceInfo", "maxPrice"),
        ("customerRequirementsInfo", "customerRequirementInfo",
         "contractConditionsInfo", "maxPriceInfo", "maxPrice"),
    )
    publish = _datetime_any(
        data,
        ("commonInfo", "publishDTInEIS"),
        ("publishDate",),
    )
    deadline = _datetime_any(
        data,
        ("notificationInfo", "procedureInfo", "collectingInfo", "endDT"),
        ("procedureInfo", "collectingInfo", "endDT"),
    )
    auction = _datetime_any(
        data,
        ("notificationInfo", "procedureInfo", "summarizingDate"),
        ("procedureInfo", "summarizingDate"),
    )
    objects = _find_any(
        data,
        ("notificationInfo", "purchaseObjectsInfo"),
        ("purchaseObjectsInfo",),
    )
    if objects is None:
        objects = data
    okpd2 = _collect_codes(objects, "OKPD2")
    ktru = _collect_codes(objects, "KTRU")
    url = _text_any(data, ("commonInfo", "href"), ("href",)) or ""
    placing_way = _text_any(
        data,
        ("commonInfo", "placingWay", "name"),
        ("placingWay", "name"),
    ) or ""
    etp = _text_any(data, ("commonInfo", "ETP", "name"), ("ETP", "name")) or ""
    status = _status_from_dates(publish, deadline)
    return Tender(
        reg_number=reg_number,
        law_type=LawType.FZ_44,
        title=title,
        customer=customer,
        price_initial_rub=price,
        publish_date=publish,
        publish_date_only=publish.date() if publish else None,
        applications_deadline=deadline,
        applications_deadline_date=deadline.date() if deadline else None,
        auction_date=auction,
        platform=_platform_from_etp(etp),
        procedure_type=_procedure_type(placing_way),
        status=status,
        okpd2_codes=okpd2,
        ktru_codes=ktru,
        url_eis=url
        or (
            "https://zakupki.gov.ru/epz/order/notice/zk20/view/common-info.html"
            f"?regNumber={reg_number}"
        ),
        url_xml=(
            "https://zakupki.gov.ru/epz/order/notice/printForm/viewXml.html"
            f"?regNumber={reg_number}"
        ),
        fetched_at=datetime.now(UTC),
        source_provider=source,
    )


#: Соответствие названия ЭТП из ЕИС и нашей платформы.
_ETP_PLATFORMS = {
    "РОСЭЛТОРГ": Platform.ROSELTORG,
    "РЭК": Platform.ROSELTORG,
    "СБЕРБАНК": Platform.SBERBANK_AST,
    "ЭТП ГПБ": Platform.GPB,
    "РАСТ": Platform.RTS_TENDER,
    "ТЕХ": Platform.TEK_TORG,
    "Фабрикатор": Platform.FABRIKANT,
    "Агентство региональных закупок": Platform.AGZ_RT,
}


def _platform_from_etp(name: str) -> Platform:
    """Площадка из названия ЭТП ЕИС (неизвестные → OTHER)."""
    if not name:
        return Platform.OTHER
    upper = name.upper()
    for key, platform in _ETP_PLATFORMS.items():
        if key.upper() in upper:
            return platform
    return Platform.OTHER


def _procedure_type(placing_way: str) -> Any:
    """Способ определения поставщика из названия ЕИС."""
    from ...schemas import ProcedureType

    if not placing_way:
        return None
    text = placing_way.casefold()
    if "аукцион" in text:
        return ProcedureType.ELECTRONIC_AUCTION
    if "котиров" in text or "запрос цены" in text:
        return ProcedureType.REQUEST_QUOTATIONS
    if "предложен" in text:
        return ProcedureType.REQUEST_PROPOSALS
    if "единственн" in text:
        return ProcedureType.SINGLE_SUPPLIER
    if "конкурс" in text:
        return ProcedureType.OPEN_COMPETITION
    return ProcedureType.OTHER


def parse_notice_223(root: ET.Element, *, source: str = "eis_official") -> Tender:
    """Извещение о закупке 223-ФЗ из документа ТФФ (`purchaseNotice`)."""
    item = _find(root, "body", "item")
    data = _find(item, "purchaseNoticeData") if item is not None else None
    if data is None:
        data = _find(root, "purchaseNoticeData") or root
    reg_number = _text_at(data, "registrationNumber") or ""
    title = _text_at(data, "name") or ""
    customer = _customer_from_223(data)
    publish = _datetime_at(data, "publicationDateTime")
    deadline = _datetime_at(data, "submissionCloseDateTime")
    # `summingupDateTime` лежит внутри блока `placingProcedure`.
    auction = _datetime_at(data, "placingProcedure", "summingupDateTime")
    if auction is None:
        auction = _datetime_of(_deep_text(data, "summingupDateTime"))
    lots = _find(data, "lots")
    okpd2: list[str] = []
    price: Decimal | None = None
    if lots is not None:
        for lot in _children(lots, "lot"):
            okpd2.extend(_collect_codes(lot, "okpd2"))
            if price is None:
                # Цена и предмет лота 223-ФЗ лежат в блоке `lotData`.
                price = _decimal_at(lot, "lotData", "initialSum")
            if price is None:
                price = _decimal_at(lot, "lotData", "maxContractPrice")
    url = _text_at(data, "urlEIS")
    status = _status_from_dates(publish, deadline)
    return Tender(
        reg_number=reg_number,
        law_type=LawType.FZ_223,
        title=title,
        customer=customer,
        price_initial_rub=price,
        publish_date=publish,
        publish_date_only=publish.date() if publish else None,
        applications_deadline=deadline,
        applications_deadline_date=deadline.date() if deadline else None,
        auction_date=auction,
        platform=Platform.OTHER,
        status=status,
        okpd2_codes=okpd2,
        url_eis=url or f"https://zakupki.gov.ru/epz/order/notice/notice223/view/common-info.html?purchaseNumber={reg_number}",
        fetched_at=datetime.now(UTC),
        source_provider=source,
    )


def parse_contract_44(root: ET.Element) -> ContractFacts:
    """Контракт реестра контрактов 44-ФЗ из документа ТФФ (`contract`).

    Реальная раскладка (снята с боевого архива ЕИС, подсистема RGK):

        export
        └── contract
            ├── customer/{inn, kpp, shortName, fullName, ...}
            ├── signDate, protocolDate, publishDate
            ├── regNum = 2772392880526000038   (реестровый номер контракта)
            ├── number = 178-26-44            (номер контракта)
            ├── contractSubject = ...
            ├── priceInfo/price = 1200000.00
            ├── products/product/{KTRU/OKPD2, price}
            └── suppliersInfo/supplierInfo/{...}
    """
    data = _payload_root(root)
    customer = _find(data, "customer")
    supplier = _find(data, "suppliersInfo", "supplierInfo")
    if supplier is None:
        supplier = _deep(data, "supplierInfo")
    facts = ContractFacts(
        law_type=LawType.FZ_44,
        reg_number=_text_any(data, ("regNum",), ("regNum", "regNumber")) or "",
        contract_number=_text_any(data, ("number",), ("contractNumber")) or "",
        notice_reg_number=(
            _text_any(data, ("foundation", "fcsOrder", "order", "notificationNumber"))
            or ""
        ),
        subject=_text_any(data, ("contractSubject",), ("subjectContract")) or "",
        sign_date=_date_of(_text_any(data, ("signDate",))),
        publish_date=_datetime_of(_text_any(data, ("publishDate",))),
        price=_decimal_any(data, ("priceInfo", "price"), ("priceInfo", "totalPrice")),
        customer_inn=_text_at(customer, "inn") or _text_at(customer, "INN") or "",
        customer_name=(
            _text_at(customer, "shortName") or _text_at(customer, "fullName") or ""
        ),
        supplier_inn=_text_at(supplier, "inn") or _text_at(supplier, "INN") or "",
        supplier_name=(
            _text_at(supplier, "shortName")
            or _text_at(supplier, "fullName")
            or _text_at(supplier, "name")
            or ""
        ),
        stage_code=_text_any(data, ("statusInfo", "currentContractStage")) or "",
        url=_text_any(data, ("href",)),
    )
    products = _find(data, "products")
    facts.okpd2_codes = _collect_codes(products, "OKPD2")
    facts.ktru_codes = _collect_codes(products, "KTRU")
    return facts


def parse_contract_223(root: ET.Element) -> ContractFacts:
    """Договор закупки 223-ФЗ из документа ТФФ (`contract`, namespace 223fz/contract/1)."""
    item = _find(root, "body", "item")
    data = _find(item, "contractData")
    if data is None:
        data = _find(root, "contractData")
    if data is None:
        data = root
    customer = _find(data, "customer")
    main = _find(customer, "mainInfo")
    if main is None:
        main = customer
    supplier = _find(data, "supplierInfo")
    facts = ContractFacts(
        law_type=LawType.FZ_223,
        reg_number=_text_at(data, "registrationNumber") or "",
        # Для закупок по 44-ФЗ в 223-ФЗ-договоре хранится номер извещения 44-ФЗ.
        notice_reg_number=_text_at(data, "notice44Num") or "",
        subject=_text_at(data, "subjectContract") or _text_at(data, "name") or "",
        sign_date=_date_of(_text_at(data, "contractDate")),
        publish_date=_datetime_of(_text_at(data, "publicationDate")),
        price=_decimal_at(data, "price"),
        customer_inn=_text_at(main, "inn") or "",
        customer_name=_text_at(main, "shortName") or _text_at(main, "fullName") or "",
        supplier_inn=_text_at(supplier, "inn") or "",
        supplier_name=_text_at(supplier, "shortName") or _text_at(supplier, "name") or "",
        url=_text_at(data, "urlEIS"),
    )
    positions = _find(data, "contractPositions")
    facts.okpd2_codes = _collect_codes(positions, "okpd2")
    return facts


def _status_from_dates(publish: datetime | None, deadline: datetime | None) -> TenderStatus:
    """Статус по срокам: без сроков — «размещено», с открытым приёмом — идёт приём."""
    now = datetime.now(UTC)
    if deadline is None:
        return TenderStatus.PUBLISHED
    deadline_utc = deadline if deadline.tzinfo else deadline.replace(tzinfo=UTC)
    if deadline_utc >= now:
        return TenderStatus.APPLICATIONS_OPEN
    if publish is None:
        return TenderStatus.APPLICATIONS_CLOSED
    return TenderStatus.IN_PROGRESS


def parse_document(raw: bytes | str) -> tuple[str | None, Any]:
    """Определить вид XML-документа ТФФ и разобрать его.

    Возвращает пару ``(kind, parsed)``: ``kind`` — ``notice44`` / ``notice223`` /
    ``contract44``, ``parsed`` — `Tender` или `ContractFacts`. Для неизвестных
    документов — ``(None, None)``.
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None, None
    kind = document_kind(root)
    if kind == "notice44":
        return kind, parse_notice_44(root)
    if kind == "notice223":
        return kind, parse_notice_223(root)
    if kind == "contract44":
        return kind, parse_contract_44(root)
    if kind == "contract223":
        return kind, parse_contract_223(root)
    return None, None


def parse_documents(files: dict[str, bytes]) -> list[tuple[str, Any]]:
    """Разобрать все XML-документы архива: ``[(kind, parsed), ...]``.

    Для 223-ФЗ архив содержит несколько версий одного извещения
    (`purchaseNotice_<номер>_<версия>_*.xml`) — берётся только последняя.
    """
    parsed: list[tuple[str, Any, str]] = []
    for name, raw in files.items():
        if not name.lower().endswith(".xml"):
            continue
        kind, value = parse_document(raw)
        if kind is not None and value is not None:
            parsed.append((kind, value, name))

    # Версии 223-ФЗ: оставляем последнюю по номеру извещения.
    latest: dict[str, tuple[int, int, Any]] = {}
    order: list[str] = []
    rest: list[tuple[str, Any]] = []
    for index, (kind, value, name) in enumerate(parsed):
        if kind != "notice223":
            rest.append((kind, value))
            continue
        key = getattr(value, "reg_number", "") or f"__anonymous_{index}"
        version = _notice_version(name)
        if version is None:
            rest.append((kind, value))
            continue
        current = latest.get(key)
        if current is None:
            order.append(key)
            latest[key] = (version, index, value)
        elif version > current[0]:
            latest[key] = (version, index, value)

    out = list(rest)
    for key in order:
        out.append(("notice223", latest[key][2]))
    return out


#: Имя файла извещения 223-ФЗ: purchaseNotice_<номер>_<версия>_...
_PURCHASE_NOTICE_FILE_RE = re.compile(
    r"^purchaseNotice_(?P<number>\d+)_(?P<version>\d+)_", re.IGNORECASE
)


def _notice_version(file_name: str) -> int | None:
    """Номер версии извещения 223-ФЗ из имени файла архива."""
    match = _PURCHASE_NOTICE_FILE_RE.match(Path(file_name).name)
    if match is None:
        return None
    try:
        return int(match.group("version"))
    except ValueError:  # pragma: no cover — версия всегда цифры
        return None


def documents_from_tender(tender: Tender, files: list[bytes]) -> list[Document]:
    """Собрать вложения из архива ЕИС.

    В реальных извещениях вложения лежат в `attachmentsInfo/attachmentInfo`
    (имя файла, размер, ссылка, вид документа).
    """
    docs: list[Document] = []
    for raw in files:
        try:
            root = ET.fromstring(raw.decode("utf-8", "replace"))
        except (ET.ParseError, UnicodeDecodeError):
            continue
        element = _document_root(root)
        for node in element.iter():
            if local_name(node.tag) not in ("attachmentInfo", "attachment"):
                continue
            name = _text_at(node, "fileName") or _text_at(node, "name")
            url = _text_at(node, "url")
            if not name or not url:
                continue
            docs.append(
                Document(
                    title=name,
                    url=url,
                    file_type=_file_type(name),
                    size_bytes=_int_at(node, "fileSize"),
                )
            )
    return docs


def _int_at(el: ET.Element | None, *path: str) -> int | None:
    raw = _text_at(el, *path)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _file_type(name: str) -> FileType:
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    mapping = {
        "pdf": FileType.PDF,
        "doc": FileType.DOC,
        "docx": FileType.DOCX,
        "xls": FileType.XLS,
        "xlsx": FileType.XLSX,
        "rtf": FileType.RTF,
        "zip": FileType.ZIP,
    }
    return mapping.get(suffix, FileType.OTHER)


__all__ = [
    "ContractFacts",
    "NS_CONTRACT_223",
    "NS_INTEGRATION_44",
    "NS_PURCHASE_223",
    "document_kind",
    "documents_from_tender",
    "parse_contract_44",
    "parse_contract_223",
    "parse_document",
    "parse_documents",
    "parse_notice_44",
    "parse_notice_223",
]
