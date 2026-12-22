"""Терминология ЕИС: подсистемы, типы документов и операции сервиса отдачи.

Источники — схемы ЕИС 17.0 итерация 2 (`44fz/Схемы 17.0 итерация 2`):

* `getDocsIP-ws-api.xsd` — перечисление `commonSubsystemType`
  (подсистемы, документы которых отдаёт сервис отдачи) и структуры
  запросов `getDocsByOrgRegion` / `getDocsByReestrNumber` / `getNsi`;
* справочник `nsiDocumentTypes` — типы документов по подсистемам
  (`isDistributedPublicly = true` — публично распространяемые).

Мы не придумываем своих терминов: «документ» в ЕИС — это запись в
подсистеме (ПРИЗ, РИ223, РГК, РД223 …), а не «тендер» или «контракт».
"""

from __future__ import annotations

from typing import Any, Final

#: Подсистема — хранилище документов ЕИС.
PRIZ: Final = "PRIZ"  # ПРИЗ: извещения и протоколы 44-ФЗ
RI223: Final = "RI223"  # РИ223: извещения и протоколы 223-ФЗ
RGK: Final = "RGK"  # РГК: реестр контрактов 44-ФЗ
RD223: Final = "RD223"  # РД223: реестр договоров 223-ФЗ

#: Все подсистемы, которые умеет отдавать сервис отдачи документов.
SUBSYSTEMS: Final[tuple[str, ...]] = (PRIZ, RI223, RGK, RD223)

#: Человекочитаемое название подсистемы.
SUBSYSTEM_TITLES: Final[dict[str, str]] = {
    PRIZ: "ПРИЗ — размещённые документы 44-ФЗ (извещения, протоколы)",
    RI223: "РИ223 — размещённые документы 223-ФЗ (извещения, протоколы)",
    RGK: "РГК — реестр контрактов 44-ФЗ",
    RD223: "РД223 — реестр договоров 223-ФЗ",
}

#: Подсистемы с извещениями о закупке.
NOTICE_SUBSYSTEMS: Final[tuple[str, ...]] = (PRIZ, RI223)
#: Подсистемы с контрактами и договорами закупки.
CONTRACT_SUBSYSTEMS: Final[tuple[str, ...]] = (RGK, RD223)

#: Типы документов, которые сервис отдачи отдаёт публично
#: (справочник `nsiDocumentTypes`, `isDistributedPublicly = true`).
DOCUMENT_TYPES: Final[dict[str, tuple[str, ...]]] = {
    PRIZ: (
        "epNotificationEF2020",  # Извещение о проведении ЭА20
        "epNotificationEZK2020",  # Извещение о проведении ЭЗК20
        "epNotificationEZT2020",  # Извещение о проведении ЭЗТ
        "epNotificationEOK2020",  # Извещение о проведении ЭОК20
        "epNotificationCancel",  # Извещение об отмене определения поставщика
        "epNotificationCancelFailure",  # Отмена извещения об отмене
        "epProtocolEF2020Final",  # Протокол подведения итогов ЭА20
        "epProtocolEZK2020Final",  # Протокол подведения итогов ЭЗК20
        "epProtocolEZT2020Final",  # Протокол подведения итогов ЭЗТ
        "epProtocolEOK2020Final",  # Протокол подведения итогов ЭОК20
        "epProtocolCancel",  # Информация об отмене протокола
        "epProtocolDeviation",  # Протокол признания участника уклонившимся
        "epProtocolEvasion",  # Протокол об отказе в заключении контракта
    ),
    RI223: ("purchaseNotice",),  # Извещение о закупке
    RGK: (
        "contract",  # Информация о заключённом контракте
        "contractProcedure",  # Информация об исполнении (расторжении) контракта
        "contractCancel",  # Информация об аннулировании контракта
        "contractProcedureCancel",  # Информация об отмене исполнения контракта
        "contractAvailableForElAct",  # Квитанция о доступности для ЭЛ
    ),
    RD223: ("contract",),  # Договор закупки
}

#: Тип документа по умолчанию для подсистемы.
DEFAULT_DOCUMENT_TYPE: Final[dict[str, str]] = {
    PRIZ: "epNotificationEF2020",
    RI223: "purchaseNotice",
    RGK: "contract",
    RD223: "contract",
}

#: Операции сервиса отдачи документов (`WebServiceGetDocsIP.wsdl`).
#: `channel` — в каком канале операция доступна: `token` (GetDocsIP,
#: доступ по текстовому токену) или `system` (GetDocsMIS, mTLS).
OPERATIONS: Final[tuple[dict[str, Any], ...]] = (
    {
        "name": "getDocsByOrgRegion",
        "channel": "token",
        "subsystems": list(SUBSYSTEMS),
        "selection": [
            "orgRegion",
            "subsystemType",
            "documentType44",
            "documentType223",
            "periodInfo/exactDate",
            "reestrNumber",
        ],
        "description": (
            "Документы подсистемы за регион заказчика и дату. Регион — "
            "двузначный код КЛАДР (тип `orgRegionKladrType`, ровно 2 "
            "символа); тип документа обязателен, иначе ЕИС отвечает кодом 28."
        ),
    },
    {
        "name": "getDocsByReestrNumber",
        "channel": "token",
        "subsystems": list(SUBSYSTEMS),
        "selection": ["subsystemType", "reestrNumber"],
        "description": (
            "Документы подсистемы по реестровому номеру. Регион не нужен."
        ),
    },
    {
        "name": "getNsi",
        "channel": "token",
        "subsystems": [],
        "selection": ["nsiCode44", "nsiCode223", "nsiKind"],
        "description": (
            "Справочники ЕИС (НСИ). Код справочника 44-ФЗ или 223-ФЗ — "
            "ровно один (`nsiCode44` / `nsiCode223`); `nsiKind` — `all` или "
            "`inc`."
        ),
    },
    {
        "name": "getEADocs",
        "channel": "token",
        "subsystems": [PRIZ],
        "selection": ["periodInfo", "orgOwnerInfo", "orgType"],
        "description": "Документы по организации-владельцу (СПЗ-код).",
    },
    {
        "name": "getDocSignaturesByUrl",
        "channel": "token",
        "subsystems": [],
        "selection": ["url"],
        "description": "Электронная подпись документа по ссылке.",
    },
    {
        "name": "getPreparedPart",
        "channel": "token",
        "subsystems": [],
        "selection": ["guid", "partNumber"],
        "description": "Часть подготовленного пакета документов.",
    },
)


def is_notice(subsystem: str) -> bool:
    """Подсистема с извещениями (а не с контрактами)."""
    return subsystem in NOTICE_SUBSYSTEMS


def is_contract(subsystem: str) -> bool:
    """Подсистема с контрактами и договорами."""
    return subsystem in CONTRACT_SUBSYSTEMS


def default_document_type(subsystem: str) -> str | None:
    """Тип документа по умолчанию для подсистемы."""
    return DEFAULT_DOCUMENT_TYPE.get(subsystem)


def document_types(subsystem: str) -> tuple[str, ...]:
    """Публично распространяемые типы документов подсистемы."""
    return DOCUMENT_TYPES.get(subsystem, ())


def operations(channel: str | None = None) -> list[dict[str, Any]]:
    """Операции сервиса отдачи документов (по каналу, если он указан)."""
    if channel is None:
        return [dict(op) for op in OPERATIONS]
    return [dict(op) for op in OPERATIONS if op["channel"] == channel]


__all__ = [
    "CONTRACT_SUBSYSTEMS",
    "DEFAULT_DOCUMENT_TYPE",
    "DOCUMENT_TYPES",
    "NOTICE_SUBSYSTEMS",
    "OPERATIONS",
    "PRIZ",
    "RD223",
    "RGK",
    "RI223",
    "SUBSYSTEMS",
    "SUBSYSTEM_TITLES",
    "default_document_type",
    "document_types",
    "is_contract",
    "is_notice",
    "operations",
]
