"""Построители запросов к сервису отдачи документов ЕИС (GetDocsMIS).

Структура запросов — по схеме `getDocsMIS-ws-api.xsd` (ЕИС 17.0 итерация 2).
Каждый запрос начинается с индексной карточки информационного пакета:

    index/id            — глобальный идентификатор запроса (GUID)
    index/sender        — код системы отправителя (сверяется с сертификатом)
    index/createDateTime — дата и время формирования пакета
    index/mode          — PROD (промышленная эксплуатация) | TEST
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

#: Подсистема ЕИС с размещёнными извещениями 44-ФЗ.
SUBSYSTEM_PRIZ_44 = "PRIZ"
#: Подсистема ЕИС с извещениями о закупках 223-ФЗ.
SUBSYSTEM_RI_223 = "RI223"
#: Реестр контрактов 44-ФЗ.
SUBSYSTEM_RGK_44 = "RGK"
#: Реестр договоров 223-ФЗ.
SUBSYSTEM_RD_223 = "RD223"

#: Закон для `getDocsParticular`.
FZ_TYPE_44 = "44fz"
FZ_TYPE_223 = "223fz"

#: Режим работы сервиса.
MODE_PROD = "PROD"
MODE_TEST = "TEST"

#: Смещение часового пояса, которое ждёт ЕИС в датах отбора.
TZ_OFFSET = "+3"


def build_index(
    sender: str | None = None,
    *,
    mode: str = MODE_PROD,
    request_id: str | None = None,
    created: datetime | None = None,
) -> dict[str, Any]:
    """Индексная карточка информационного пакета.

    В канале интегратора (`getDocsMIS`) карточка содержит код системы
    отправителя — ЕИС сверяет его с сертификатом. В канале токена
    (`getDocsIP`) поля `sender` в схеме нет, поэтому он не передаётся.
    """
    moment = created or datetime.now(UTC)
    index: dict[str, Any] = {
        "id": request_id or str(uuid.uuid4()),
        "createDateTime": moment.isoformat(),
        "mode": mode,
    }
    if sender:
        index["sender"] = sender
    return index


def _gyear(year: int) -> tuple[int, None]:
    """Значение `xs:gYear` в представлении zeep: пара (год, часовой пояс).

    В XSD ЕИС `yearNumber` имеет тип `base:yearNewType` — это `xs:gYear`,
    который zeep сериализует только из кортежа.
    """
    return (year, None)


def build_period(
    *,
    year: int | None = None,
    month: int | None = None,
    exact_date: str | None = None,
) -> dict[str, Any]:
    """Период отбора документов: год, месяц или конкретная дата (+03:00)."""
    if exact_date:
        return {"exactDate": exact_date}
    if month is not None:
        return {
            "monthInfo": {
                "monthNumber": month,
                "yearNumber": _gyear(year) if year is not None else None,
                "offsetTimeZone": TZ_OFFSET,
            }
        }
    if year is not None:
        return {"yearInfo": {"yearNumber": _gyear(year), "offsetTimeZone": TZ_OFFSET}}
    raise ValueError("Нужно указать год, месяц или конкретную дату отбора")


def build_get_docs_particular(
    sender: str,
    *,
    fz_type: str,
    period: dict[str, Any],
    customer_inn: str | None = None,
    customer_kpp: str | None = None,
    supplier_inn: str | None = None,
    supplier_kpp: str | None = None,
    purchase_code: str | None = None,
    kbk: list[str] | None = None,
    okpd2: list[str] | None = None,
    mode: str = MODE_PROD,
) -> dict[str, Any]:
    """`getDocsParticularRequest` — поиск размещённых контрактов/договоров.

    Фильтры взаимоисключающие: ЕИС ждёт ровно один из блоков выбора —
    организация-заказчик, организация-поставщик, ИКЗ/реестровый номер,
    КБК или ОКПД2.
    """
    selection: dict[str, Any] = {"fzType": fz_type, "periodInfo": period}
    chosen = 0
    if customer_inn:
        selection["organizationCustomer"] = {
            "inn": customer_inn,
            "kpp": customer_kpp,
        }
        chosen += 1
    if supplier_inn:
        selection["organizationSupplier"] = {
            "inn": supplier_inn,
            "kpp": supplier_kpp,
        }
        chosen += 1
    if purchase_code:
        selection["purchaseCode"] = purchase_code
        chosen += 1
    if kbk:
        selection["KBK"] = list(kbk)
        chosen += 1
    if okpd2:
        selection["OKPD2"] = list(okpd2)
        chosen += 1
    if chosen == 0:
        raise ValueError(
            "Нужен хотя бы один фильтр отбора: заказчик, поставщик, ИКЗ, КБК или ОКПД2"
        )
    if chosen > 1:
        raise ValueError("ЕИС допускает только один блок отбора документов за запрос")
    return {"index": build_index(sender, mode=mode), "selectionParams1": selection}


def build_get_public_docs_by_reg_number(
    sender: str,
    *,
    reg_number: str,
    law: str,
    mode: str = MODE_PROD,
) -> dict[str, Any]:
    """`getPublicDocsByReestrNumberRequest` — публичные документы по реестровому номеру.

    Для 44-ФЗ — подсистема PRIZ, для 223-ФЗ — RI223. Документы запрашиваются
    по всем организациям (`isAllOrganizations*`), т.к. извещение публично.
    """
    if law == "223-fz":
        selection = {
            "selectionParams223": {
                "subsystemType": SUBSYSTEM_RI_223,
                "reestrNumber": reg_number,
                "isAllOrganizations223": True,
            }
        }
    else:
        selection = {
            "selectionParams44": {
                "subsystemType": SUBSYSTEM_PRIZ_44,
                "reestrNumber": reg_number,
                "isAllOrganizations44": True,
            }
        }
    return {"index": build_index(sender, mode=mode), **selection}


def build_get_analytical_reports(
    sender: str,
    *,
    analytical_report: str,
    period: dict[str, Any],
    mode: str = MODE_PROD,
) -> dict[str, Any]:
    """`getAnalyticalReportsRequest` — аналитические отчёты подсистемы мониторинга."""
    return {
        "index": build_index(sender, mode=mode),
        "selectionParams": {
            "analyticalReport": analytical_report,
            "periodInfo": period,
        },
    }


def build_get_nsi(
    sender: str,
    *,
    nsi_code: str,
    nsi_kind: str = "all",
    hidden: bool | None = None,
    law: str = "44-fz",
    mode: str = MODE_PROD,
) -> dict[str, Any]:
    """`getNsiRequest` — справочник ЕИС (НСИ).

    `isHidden` в схеме имеет `fixed="true"`, поэтому для публичных справочников
    его не нужно указывать — ЕИС сам найдёт публичную версию.
    """
    if law == "223-fz":
        selection = {"nsiCode": nsi_code, "nsiKind": nsi_kind}
        if hidden:
            selection["isHidden"] = True
        return {
            "index": build_index(sender, mode=mode),
            "selectionParams223": selection,
        }
    selection = {"nsiCode": nsi_code, "nsiKind": nsi_kind}
    if hidden:
        selection["isHidden"] = True
    return {
        "index": build_index(sender, mode=mode),
        "selectionParams44": selection,
    }


# --- канал токена: сервис отдачи документов для физлиц и ИП (GetDocsIP) ----

#: Тип документа 44-ФЗ в архиве ХД (закупка для государственных нужд).
DOCUMENT_TYPE_44 = "epNotificationEF2020"
#: Тип документа 223-ФЗ в архиве ХД (извещение о закупке).
DOCUMENT_TYPE_223 = "purchaseNotice"


def build_ip_get_docs_by_org_region(
    sender: str | None = None,
    *,
    org_region: str,
    exact_date: str,
    subsystem_type: str = SUBSYSTEM_PRIZ_44,
    document_type: str | None = None,
    reestr_number: str | None = None,
    mode: str = MODE_PROD,
) -> dict[str, Any]:
    """`getDocsByOrgRegionRequest` канала токена.

    Отбор идёт по региону заказчика (КЛАДР) и дате размещения; тип документа
    различается для 44-ФЗ (`documentType44`) и 223-ФЗ (`documentType223`).
    """
    selection: dict[str, Any] = {
        "orgRegion": org_region,
        "subsystemType": subsystem_type,
        "periodInfo": {"exactDate": exact_date},
    }
    if document_type:
        key = "documentType223" if subsystem_type.endswith("223") else "documentType44"
        selection[key] = document_type
    if reestr_number:
        selection["reestrNumber"] = reestr_number
    return {"index": build_index(sender, mode=mode), "selectionParams": selection}


def build_ip_get_docs_by_reestr_number(
    sender: str | None = None,
    *,
    reestr_number: str,
    subsystem_type: str = SUBSYSTEM_PRIZ_44,
    mode: str = MODE_PROD,
) -> dict[str, Any]:
    """`getDocsByReestrNumberRequest` канала токена."""
    return {
        "index": build_index(sender, mode=mode),
        "selectionParams": {
            "subsystemType": subsystem_type,
            "reestrNumber": reestr_number,
        },
    }


def build_ip_get_nsi(
    sender: str | None = None,
    *,
    nsi_code: str | None = None,
    nsi_code_223: str | None = None,
    nsi_kind: str = "all",
    mode: str = MODE_PROD,
) -> dict[str, Any]:
    """`getNsiRequest` канала токена (справочник ЕИС).

    Справочники 44-ФЗ и 223-ФЗ — разные ветки выбора (`nsiCode44` /
    `nsiCode223`), причём схема задаёт их как `xs:choice`: код справочника
    ровно один. Код 223-ФЗ берётся из справочника `nsiAllList` ветки 223.
    """
    if bool(nsi_code) == bool(nsi_code_223):
        raise ValueError(
            "Код справочника ЕИС: нужен ровно один — nsi_code (44-ФЗ) "
            "или nsi_code_223 (223-ФЗ)."
        )
    selection: dict[str, Any] = {"nsiKind": nsi_kind}
    if nsi_code:
        selection["nsiCode44"] = nsi_code
    else:
        selection["nsiCode223"] = nsi_code_223
    return {
        "index": build_index(sender, mode=mode),
        "selectionParams": selection,
    }


def build_ip_get_ea_docs(
    sender: str | None = None,
    *,
    org_region: str | None = None,
    spz_code: str | None = None,
    exact_date: str | None = None,
    contract_reg_number: str | None = None,
    mode: str = MODE_PROD,
) -> dict[str, Any]:
    """`getEADocsRequest` канала токена.

    Отбор по организации-владельцу: `orgOwnerInfo/regNum` — код по СПЗ
    (11 цифр, тип `spzNumType`); кодам СПЗ соответствуют записи справочника
    `nsiOrganization`.
    """
    selection: dict[str, Any] = {}
    if org_region or exact_date:
        period: dict[str, Any] = {}
        if exact_date:
            period["exactDate"] = exact_date
        if org_region:
            period["orgRegion"] = org_region
        selection["periodInfo"] = period
    if spz_code:
        selection.setdefault("periodInfo", {})["orgOwnerInfo"] = {"regNum": spz_code}
    if contract_reg_number:
        selection["contractRegNum"] = contract_reg_number
    if not selection:
        raise ValueError(
            "getEADocs: нужен хотя бы один параметр отбора — код СПЗ, "
            "регион с датой или реестровый номер контракта."
        )
    return {"index": build_index(sender, mode=mode), "selectionParams": selection}


__all__ = [
    "DOCUMENT_TYPE_223",
    "DOCUMENT_TYPE_44",
    "FZ_TYPE_44",
    "FZ_TYPE_223",
    "MODE_PROD",
    "MODE_TEST",
    "SUBSYSTEM_PRIZ_44",
    "SUBSYSTEM_RD_223",
    "SUBSYSTEM_RGK_44",
    "SUBSYSTEM_RI_223",
    "build_get_analytical_reports",
    "build_get_docs_particular",
    "build_ip_get_ea_docs",
    "build_get_nsi",
    "build_get_public_docs_by_reg_number",
    "build_index",
    "build_ip_get_docs_by_org_region",
    "build_ip_get_docs_by_reestr_number",
    "build_ip_get_nsi",
    "build_period",
]
