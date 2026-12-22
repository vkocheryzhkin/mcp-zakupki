#!/usr/bin/env python
"""Синхронизация интеграционных схем ЕИС в пакет `mcp_zakupki`.

Источники (по умолчанию):

    44-ФЗ  — «Схемы 17.0 итерация 2» (Альбом ТФФ ЕИС)
    223-ФЗ — «Интеграционные схемы 223-ФЗ 16.3»

Скрипт копирует нужные файлы в
`src/mcp_zakupki/providers/eis_official/data/`, пересчитывает sha256,
обновляет `data/manifest.json` и константы версий в `versions.py`.

Использование:

    python scripts/sync_eis_schemas.py            # пересобрать
    python scripts/sync_eis_schemas.py --check    # проверить расхождения (CI)

Пути к источникам переопределяются флагами `--source-fz44` / `--source-fz223`
или переменными окружения `EIS_FZ44_DOCS` / `EIS_FZ223_DOCS`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE = REPO_ROOT / "src" / "mcp_zakupki" / "providers" / "eis_official"
DATA_DIR = PACKAGE / "data"
VERSIONS_PY = PACKAGE / "versions.py"

DEFAULT_FZ44 = r"C:\Work\spbu\44fz"
DEFAULT_FZ223 = r"C:\Work\spbu\223fz"

# Файлы, которые едут в пакет (путь относительно каталога набора схем).
VENDORED_FZ44 = [
    "BaseTypes.xsd",
    "GetDocsWS/GetDocsMIS/getDocsMIS-ws-api.xsd",
    "GetDocsWS/GetDocsMIS/WSDL/WebServiceGetDocsMis.wsdl",
    "GetDocsWS/GetDocsIndividualPerson/getDocsIP-ws-api.xsd",
    "GetDocsWS/GetDocsIndividualPerson/WSDL/WebServiceGetDocsIP.wsdl",
]
VENDORED_FZ223 = [
    "Types.xsd",
    "purchase.xsd",
    "contract.xsd",
]

# Файлы, на которые ссылаются vendored-схемы, но которые не везём в пакет:
# сверяем их хеши, чтобы ловить расхождение версий.
REFERENCED_FZ44 = [
    "CommonTypes.xsd",
    "IntegrationTypes.xsd",
    "IntegrationEPTypes.xsd",
    "IntegrationCPTypes.xsd",
    "IntegrationSMTypes.xsd",
    "IntegrationTPTypes.xsd",
    "IntegrationKOTypes.xsd",
    "IntegrationCETypes.xsd",
    "IntegrationURTypes.xsd",
    "Integration615Types.xsd",
    "fcsIntegration.xsd",
    "fcsPrintForm.xsd",
    "docs-ws-api.xsd",
]

VERSION_BLOCK = """# --- BEGIN AUTO-GENERATED SCHEMA VERSIONS (scripts/sync_eis_schemas.py) ---
FZ44_SCHEMA_VERSION = {fz44_version!r}
FZ44_SCHEMA_ITERATION = {fz44_iteration!r}
FZ223_SCHEMA_VERSION = {fz223_version!r}
# --- END AUTO-GENERATED SCHEMA VERSIONS ---
"""


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_fz44_root(source: Path) -> Path:
    """Каталог с набором схем 44-ФЗ (внутри исходника может быть вложен)."""
    candidates = [p for p in source.rglob("BaseTypes.xsd") if "GetDocsWS" not in str(p)]
    if not candidates:
        raise SystemExit(f"Не найден BaseTypes.xsd под {source}")
    # Берём каталог, где лежит BaseTypes.xsd и GetDocsWS/.
    for cand in candidates:
        if (cand.parent / "GetDocsWS").is_dir():
            return cand.parent
    return candidates[0].parent


def find_fz223_root(source: Path) -> Path:
    candidates = list(source.rglob("purchase.xsd"))
    if not candidates:
        raise SystemExit(f"Не найден purchase.xsd под {source}")
    return candidates[0].parent


def detect_fz44_version(root: Path) -> tuple[str, int]:
    """Версия 44-ФЗ из имени каталога набора: «Схемы 17.0 итерация 2»."""
    name = root.name
    m = re.search(r"(\d+\.\d+)(?:\s*итерация\s*(\d+))?", name, re.IGNORECASE)
    if not m:
        raise SystemExit(f"Не удалось определить версию 44-ФЗ из имени каталога: {name!r}")
    version = m.group(1)
    iteration = int(m.group(2)) if m.group(2) else 0
    return version, iteration


def detect_fz223_version(root: Path) -> str:
    """Версия 223-ФЗ из имени каталога набора: «Интеграционные схемы 223-ФЗ 16.3»."""
    m = re.search(r"(\d+\.\d+)\s*$", root.name)
    if not m:
        raise SystemExit(f"Не удалось определить версию 223-ФЗ из имени каталога: {root.name!r}")
    return m.group(1)


def update_versions_py(fz44_version: str, fz44_iteration: int, fz223_version: str) -> None:
    text = VERSIONS_PY.read_text(encoding="utf-8")
    block = VERSION_BLOCK.format(
        fz44_version=fz44_version,
        fz44_iteration=fz44_iteration,
        fz223_version=fz223_version,
    )
    pattern = re.compile(
        r"# --- BEGIN AUTO-GENERATED SCHEMA VERSIONS \(scripts/sync_eis_schemas\.py\) ---.*?"
        r"# --- END AUTO-GENERATED SCHEMA VERSIONS ---",
        re.DOTALL,
    )
    if not pattern.search(text):
        raise SystemExit(f"В {VERSIONS_PY} нет блока автогенерации версий")
    VERSIONS_PY.write_text(pattern.sub(block, text), encoding="utf-8")


def collect(root: Path, rel_paths: list[str], *, vendored: bool) -> dict:
    out: dict[str, dict] = {}
    for rel in rel_paths:
        src = root / rel
        if not src.exists():
            raise SystemExit(f"Нет файла схемы: {src}")
        out[rel] = {
            "sha256": sha256(src),
            "size": src.stat().st_size,
            "vendored": vendored,
        }
    return out


def sync(source_fz44: Path, source_fz223: Path) -> int:
    fz44_root = find_fz44_root(source_fz44)
    fz223_root = find_fz223_root(source_fz223)
    fz44_version, fz44_iteration = detect_fz44_version(fz44_root)
    fz223_version = detect_fz223_version(fz223_root)

    if DATA_DIR.exists():
        shutil.rmtree(DATA_DIR)
    (DATA_DIR / "fz44").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "fz223").mkdir(parents=True, exist_ok=True)

    files: dict[str, dict] = {}
    for rel in VENDORED_FZ44:
        src = fz44_root / rel
        dst = DATA_DIR / "fz44" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        files[f"fz44/{rel}"] = {
            "sha256": sha256(dst),
            "size": dst.stat().st_size,
            "source": str(src),
        }
    for rel in VENDORED_FZ223:
        src = fz223_root / rel
        dst = DATA_DIR / "fz223" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        files[f"fz223/{rel}"] = {
            "sha256": sha256(dst),
            "size": dst.stat().st_size,
            "source": str(src),
        }
    for rel, meta in collect(fz44_root, REFERENCED_FZ44, vendored=False).items():
        files[f"fz44/{rel}"] = {**meta, "source": str(fz44_root / rel)}

    manifest = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "fz44": {
            "version": fz44_version,
            "iteration": fz44_iteration,
            "label": f"{fz44_version} итерация {fz44_iteration}",
            "source_dir": str(fz44_root),
        },
        "fz223": {
            "version": fz223_version,
            "label": fz223_version,
            "source_dir": str(fz223_root),
        },
        "files": files,
    }
    (DATA_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    update_versions_py(fz44_version, fz44_iteration, fz223_version)

    print(f"44-ФЗ:  {manifest['fz44']['label']}  <- {fz44_root}")
    print(f"223-ФЗ: {manifest['fz223']['label']}  <- {fz223_root}")
    print(f"Файлов в пакете: {len(VENDORED_FZ44) + len(VENDORED_FZ223)}, манифест: {DATA_DIR / 'manifest.json'}")
    return 0


def check() -> int:
    manifest_path = DATA_DIR / "manifest.json"
    if not manifest_path.exists():
        print("Манифест отсутствует — выполните scripts/sync_eis_schemas.py")
        return 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    problems: list[str] = []
    for rel, meta in manifest["files"].items():
        path = DATA_DIR / rel
        if not meta.get("vendored", False):
            continue
        if not path.exists():
            problems.append(f"отсутствует файл {rel}")
            continue
        digest = sha256(path)
        if digest != meta["sha256"]:
            problems.append(f"хеш не совпадает: {rel}")
    for meta in manifest["files"].values():
        src = Path(meta.get("source", ""))
        if meta.get("vendored") is False and src.exists():
            if sha256(src) != meta["sha256"]:
                problems.append(f"исходная схема изменилась: {src}")
    if problems:
        print("Расхождения с манифестом:")
        for p in problems:
            print("  -", p)
        print("Пересоберите: python scripts/sync_eis_schemas.py")
        return 1
    print(
        f"Схемы актуальны: 44-ФЗ {manifest['fz44']['label']}, "
        f"223-ФЗ {manifest['fz223']['label']}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-fz44", default=os.environ.get("EIS_FZ44_DOCS", DEFAULT_FZ44))
    parser.add_argument("--source-fz223", default=os.environ.get("EIS_FZ223_DOCS", DEFAULT_FZ223))
    parser.add_argument("--check", action="store_true", help="только проверить, не пересобирать")
    args = parser.parse_args(argv)
    if args.check:
        return check()
    return sync(Path(args.source_fz44), Path(args.source_fz223))


if __name__ == "__main__":
    sys.exit(main())
