"""Загрузка переменных окружения из файла `.env` без внешних зависимостей.

Файл читается один раз при старте сервера (`server.main()`), переменные из
окружения имеют приоритет: `.env` не перезаписывает уже установленные
`MCP_ZAKUPKI_*`. Это позволяет держать локальные настройки в репозитории и
не мешать переменным, заданным в окружении или в конфиге MCP-клиента.

Поддерживаемый формат:

    # комментарий
    MCP_ZAKUPKI_PROVIDERS=eis_public,eis_official
    export MCP_ZAKUPKI_EIS_TOKEN="токен с кавычками"
    MCP_ZAKUPKI_EIS_CERT='C:\\certs\\cert.pfx'
"""

from __future__ import annotations

import os
from pathlib import Path

#: Имя переменной с явным путём к файлу.
ENV_FILE_VAR = "MCP_ZAKUPKI_ENV_FILE"

#: Префикс переменных пакета (всё остальное из файла тоже читается).
_PREFIX = "MCP_ZAKUPKI_"


def find_env_file(start: Path | None = None) -> Path | None:
    """Найти файл `.env`: явный путь → текущий каталог → корень репозитория."""
    explicit = os.environ.get(ENV_FILE_VAR)
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None
    cwd = (start or Path.cwd()).resolve()
    candidate = cwd / ".env"
    if candidate.is_file():
        return candidate
    # Запуск из исходников: src/mcp_zakupki/env_file.py → корень репозитория.
    repo_root = Path(__file__).resolve().parents[2]
    candidate = repo_root / ".env"
    if candidate.is_file():
        return candidate
    return None


def parse_env_file(path: Path) -> dict[str, str]:
    """Разобрать `.env` в словарь (без побочных эффектов)."""
    values: dict[str, str] = {}
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return values
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            # Значение без кавычек: комментарий начинается с « #».
            hash_pos = value.find(" #")
            if hash_pos != -1:
                value = value[:hash_pos].rstrip()
        values[key] = value
    return values


def load_env_file(
    path: Path | None = None,
    *,
    override: bool = False,
) -> dict[str, str]:
    """Загрузить `.env` в `os.environ`. Вернуть применённые значения.

    Уже установленные переменные не перезаписываются (если `override=False`).
    """
    target = path or find_env_file()
    if target is None or not target.is_file():
        return {}
    applied: dict[str, str] = {}
    for key, value in parse_env_file(target).items():
        if not override and key in os.environ:
            continue
        os.environ[key] = value
        applied[key] = value
    return applied


__all__ = ["ENV_FILE_VAR", "find_env_file", "load_env_file", "parse_env_file"]
