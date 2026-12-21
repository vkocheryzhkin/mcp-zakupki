#!/usr/bin/env python
"""Запуск MCP-сервера прямо из исходников — без установки пакета.

    python run.py                 # stdio (для MCP-клиента)
    python run.py --check-config  # что настроено
    python run.py --transport http --host 127.0.0.1 --port 8765

Скрипт подкладывает `src/` в `sys.path`, поэтому подхватывается рабочее
дерево, а не установленная копия. Сторонние зависимости (fastmcp, httpx,
pydantic, selectolax, aiosqlite, tenacity) должны быть в окружении:

    pip install fastmcp httpx pydantic selectolax aiosqlite tenacity
    pip install zeep lxml          # для провайдера eis_official

Полная установка (в т.ч. `pip install -e ".[dev,eis-official]"`) тоже
подходит — тогда `python run.py` и `atomno-mcp-zakupki` эквивалентны.
"""

from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from mcp_zakupki.server import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
