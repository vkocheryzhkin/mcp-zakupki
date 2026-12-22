"""Справочник СПЗ (Сводный перечень заказчиков): ИНН → регион и код СПЗ.

ЕИС отдаёт справочник заказчиков через `getNsi` с кодом `nsiOrganization`.
Документация схемы `base:organizationWSRef` прямо говорит: «Коды СПЗ
отдаются в составе справочника nsiOrganization» — и тип `spzNumType`
(ровно 11 цифр) совпадает со значением `regNumber` в записях справочника.

Зачем это нужно: машинный канал ЕИС отбирает документы по региону
заказчика (`orgRegion` — двузначный код КЛАДР), а не по ИНН. Поэтому
поиск по ИНН в канале `token` требует сначала узнать регион заказчика.

Объём справочника: полная выгрузка (`nsiKind=all`) — 344 части (~215 МБ),
ежедневная инкрементальная (`nsiKind=inc`) — около 37 частей. Выгрузка
складывается в локальный SQLite-кэш: первый запуск берёт полную
выгрузку, дальше — инкрементальную.

Кэш включается переменной `MCP_ZAKUPKI_EIS_SPZ_CACHE` (путь к файлу);
без неё поиск по ИНН в машинном канале недоступен — тогда по ИНН работает
публичный реестр ЕИС (`eis_public`).
"""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

#: Имя справочника в НСИ (44-ФЗ).
NSI_CODE = "nsiOrganization"

#: Код клиента SQLite: файл кэша может лежать на сетевом диске.
_TIMEOUT = 30.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS spz (
    inn         TEXT PRIMARY KEY,
    spz_code    TEXT,
    region      TEXT,
    name        TEXT,
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_spz_region ON spz(region);
CREATE INDEX IF NOT EXISTS idx_spz_code ON spz(spz_code);
"""


def cache_path(config=None) -> Path | None:
    """Путь к локальному кэшу СПЗ (None — кэш выключен)."""
    raw = ""
    if config is not None:
        raw = getattr(config.providers, "eis_spz_cache", "") or ""
    if not raw:
        raw = os.environ.get("MCP_ZAKUPKI_EIS_SPZ_CACHE", "")
    if not raw:
        return None
    path = Path(raw).expanduser()
    if path.suffix != ".sqlite":
        path = path / "spz.sqlite"
    return path


def lookup_region(inn: str, *, path: Path) -> str | None:
    """Регион заказчика (2 цифры) по ИНН из локального кэша СПЗ."""
    row = _lookup(inn, path=path)
    return row[0] if row else None


def lookup_customer(inn: str, *, path: Path) -> tuple[str, str] | None:
    """Регион и код СПЗ заказчика по ИНН из локального кэша."""
    row = _lookup(inn, path=path)
    return (row[0], row[1]) if row else None


def _lookup(inn: str, *, path: Path) -> tuple[str, str] | None:
    if not path.exists():
        return None
    try:
        with sqlite3.connect(path, timeout=_TIMEOUT) as conn:
            row = conn.execute(
                "SELECT region, spz_code FROM spz WHERE inn = ?", (inn,)
            ).fetchone()
    except sqlite3.Error as exc:  # pragma: no cover — повреждённый кэш
        logger.warning("Кэш СПЗ недоступен: %s", exc)
        return None
    return (row[0], row[1]) if row else None


def _store_batch(conn: sqlite3.Connection, rows: list[tuple[str, str, str, str]]) -> None:
    conn.executemany(
        "INSERT INTO spz (inn, spz_code, region, name, updated_at) "
        "VALUES (?,?,?,?,datetime('now')) "
        "ON CONFLICT(inn) DO UPDATE SET "
        "spz_code=excluded.spz_code, region=excluded.region, name=excluded.name, "
        "updated_at=excluded.updated_at",
        rows,
    )
    conn.commit()


def parse_spz_record(record) -> tuple[str, str, str, str] | None:
    """Разобрать запись `nsiOrganization` → (inn, spz_code, region, name).

    Иерархия КЛАДР в записи идёт парами `kladrType` → `kladrCode`;
    `kladrType=R` — регион, его код — первые две цифры `kladrCode`.
    """
    fields: dict[str, str] = {}
    for child in record:
        fields[child.tag.rsplit("}", 1)[-1]] = (child.text or "").strip()
    inn = fields.get("INN") or fields.get("inn")
    if not inn:
        return None
    region = ""
    kids = list(record.iter())
    for index, element in enumerate(kids):
        if element.tag.rsplit("}", 1)[-1] != "kladrType":
            continue
        if (element.text or "").strip() != "R":
            continue
        if index + 1 < len(kids):
            following = kids[index + 1]
            if following.tag.rsplit("}", 1)[-1] == "kladrCode":
                region = (following.text or "").strip()[:2]
                break
    return inn, fields.get("regNumber", ""), region, fields.get("shortName", "")


async def refresh_cache(client, path: Path, *, kind: str = "inc") -> int:
    """Обновить локальный кэш СПЗ из НСИ ЕИС. Возвращает число записей."""
    from . import requests as req

    path.parent.mkdir(parents=True, exist_ok=True)
    request = req.build_ip_get_nsi(nsi_code=NSI_CODE, nsi_kind=kind)
    response = await client.call("getNsi", request)
    data_info = response.dataInfo
    parts = list(getattr(data_info, "nsiArchiveInfo", None) or [])
    if not parts:
        return 0

    from .archives import download_archive, extract_xml_members

    total = 0
    conn = sqlite3.connect(path, timeout=_TIMEOUT)
    try:
        conn.executescript(_SCHEMA)
        for index, part in enumerate(parts, 1):
            payload = await download_archive(
                client.config, part.archiveUrl, headers=client.archive_headers()
            )
            members = extract_xml_members(payload)
            rows: list[tuple[str, str, str, str]] = []
            for raw in members.values():
                from xml.etree import ElementTree as ET

                try:
                    root = ET.fromstring(raw)
                except ET.ParseError:
                    continue
                for element in root.iter():
                    if element.tag.rsplit("}", 1)[-1] != "nsiOrganization":
                        continue
                    parsed = parse_spz_record(element)
                    if parsed is not None:
                        rows.append(parsed)
            if rows:
                _store_batch(conn, rows)
                total += len(rows)
            logger.info(
                "СПЗ (%s): часть %s/%s — записей %s (всего %s)",
                kind,
                index,
                len(parts),
                len(rows),
                total,
            )
    finally:
        conn.close()
    return total


async def resolve_region(inn: str, client) -> str | None:
    """Регион заказчика по ИНН: из кэша СПЗ, иначе — обновить кэш и повторить."""
    path = cache_path(getattr(client, "config", None))
    if path is None:
        return None
    region = lookup_region(inn, path=path)
    if region:
        return region
    # Пустой кэш — берём полную выгрузку, иначе — инкрементальную.
    kind = "inc" if path.exists() else "all"
    logger.info("СПЗ: обновляем кэш (%s, %s)", path, kind)
    await refresh_cache(client, path, kind=kind)
    return lookup_region(inn, path=path)


__all__ = [
    "NSI_CODE",
    "cache_path",
    "lookup_customer",
    "lookup_region",
    "parse_spz_record",
    "refresh_cache",
    "resolve_region",
]
