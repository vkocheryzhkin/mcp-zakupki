"""Версии интеграционных схем ЕИС, которым соответствует этот провайдер.

Два независимых набора документов:

* **44-ФЗ** — «Единая информационная система в сфере закупок. Единые форматы
  электронных документов» (Альбом ТФФ). Версия схем и номер итерации.
* **223-ФЗ** — «Интеграционные схемы 223-ФЗ». Версия схем.

Значения ниже проставляются автоматически скриптом
`scripts/sync_eis_schemas.py`: он копирует схемы в `data/`, пересчитывает
sha256, обновляет `data/manifest.json` и эти константы. Поэтому версия в
коде всегда совпадает с реально приложенными файлами схем.

Проверка расхождений: `python scripts/sync_eis_schemas.py --check`.
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources
from typing import Any

# --- BEGIN AUTO-GENERATED SCHEMA VERSIONS (scripts/sync_eis_schemas.py) ---
FZ44_SCHEMA_VERSION = '17.0'
FZ44_SCHEMA_ITERATION = 2
FZ223_SCHEMA_VERSION = '16.3'
# --- END AUTO-GENERATED SCHEMA VERSIONS ---



FZ44_SCHEMA_LABEL = f"{FZ44_SCHEMA_VERSION} итерация {FZ44_SCHEMA_ITERATION}"
FZ223_SCHEMA_LABEL = FZ223_SCHEMA_VERSION

#: Человекочитаемая метка версии схем, попадает в метаданные провайдера.
SCHEMA_VERSION_LABEL = f"ЕИС {FZ44_SCHEMA_LABEL} / 223-ФЗ {FZ223_SCHEMA_LABEL}"


@lru_cache(maxsize=1)
def load_manifest() -> dict[str, Any]:
    """Манифест приложенных файлов схем (создаётся скриптом синхронизации)."""
    try:
        raw = resources.files("mcp_zakupki.providers.eis_official").joinpath(
            "data/manifest.json"
        ).read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError):  # pragma: no cover - нет data/
        return {"files": {}, "fz44": {}, "fz223": {}}
    return json.loads(raw)


def schema_dir(*parts: str) -> Any:
    """Путь внутри пакета к файлам схем (для zeep и валидации)."""
    path = resources.files("mcp_zakupki.providers.eis_official").joinpath("data", *parts)
    return path


def vendored_path(rel: str) -> Any:
    """Путь к приложенному файлу схемы: ``vendored_path('fz44/BaseTypes.xsd')``."""
    return schema_dir(*rel.split("/"))


def manifest_digest(rel: str) -> str | None:
    """sha256 файла схемы из манифеста (None — файла нет в манифесте)."""
    entry = load_manifest().get("files", {}).get(rel)
    return entry.get("sha256") if entry else None


__all__ = [
    "FZ223_SCHEMA_LABEL",
    "FZ223_SCHEMA_VERSION",
    "FZ44_SCHEMA_ITERATION",
    "FZ44_SCHEMA_LABEL",
    "FZ44_SCHEMA_VERSION",
    "SCHEMA_VERSION_LABEL",
    "load_manifest",
    "manifest_digest",
    "schema_dir",
    "vendored_path",
]
