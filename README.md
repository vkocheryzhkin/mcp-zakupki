<!-- mcp-name: io.github.atomno-mcp/mcp-zakupki -->

# atomno-mcp-zakupki

MCP-сервер госзакупок: поиск тендеров на [zakupki.gov.ru](https://zakupki.gov.ru), история заказчиков и поставщиков, справочник ОКПД2. Законы 44-ФЗ, 223-ФЗ и 615-ПП — прямо в Cursor, Claude и любом клиенте MCP.

Russian public procurement search for AI agents.

[![PyPI version](https://img.shields.io/pypi/v/atomno-mcp-zakupki.svg)](https://pypi.org/project/atomno-mcp-zakupki/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-2025--06--18-purple.svg)](https://modelcontextprotocol.io)

Установили локально, прописали в конфиге Cursor / Claude Desktop / Cline —
и в одном промпте просите: *«Найди закупки по слову бумага»*.
Сервер сходит в выбранный источник
данных, нормализует ответ и вернёт LLM готовую структуру.

> **Документация:** [docs/](docs/) — источники данных, машинный обмен ЕИС
> (SOAP), версии схем. **Для агентов:** [AGENTS.md](AGENTS.md) — как
> устроен репозиторий, что можно менять и как проверять правки.

## Зачем

| Боль | Сейчас | С `atomno-mcp-zakupki` |
|---|---|---|
| Каждое утро 30–60 мин просеивать ЕИС вручную или платить 16–67 K ₽/год за Контур / Seldon | Excel-сводки + email-уведомления | Один MCP-вызов из Cursor → LLM сама фильтрует, объясняет, сравнивает |
| Скрипты на Python с `ftp.zakupki.gov.ru` сломались с января 2025 | Ищут замену через коммерческие API | Официальный сайт ЕИС: поиск, XML-карточка, карточка организации |
| AI-агент не может прочитать тендер сам | Копи-паст в чат | `get_tender(reg_number)` отдаёт доступные сведения карточки как JSON |

## Что внутри (open-клиент)

| Tool | Что делает |
|---|---|
| `search_tenders` | Поиск закупок на официальном сайте `zakupki.gov.ru`. Ключ не нужен. |
| `get_tender` | Карточка закупки по реестровому номеру (официальная XML-печатная форма). |
| `search_documents` | Документы ЕИС по подсистеме (ПРИЗ, РИ223, РГК, РД223): извещения, протоколы, контракты и договоры закупки. Фильтры — регион, цена, даты, статус исполнения. |
| `get_document` | Карточка одного документа ЕИС по реестровому номеру. |
| `lookup_okpd2` | Поиск кода ОКПД2 / КТРУ по тексту (локальный справочник, без сети). |
| `get_customer_history` | Карточка заказчика по ИНН и статус в реестре недобросовестных. Сводку объёмов сайт не считает. |
| `get_supplier_stats` | Сводка по поставщику. Без токена машинного обмена ЕИС недоступна — тулза вернёт отказ, не нули. |

> Источник по умолчанию — официальный сайт ЕИС. Покупной посредник отключён.
> Сводка объёмов и статистика поставщика без токена машинного обмена недоступны.
>
> `search_documents` и `get_document` работают в терминах самой ЕИС: документ
> лежит в подсистеме и имеет тип из справочника `nsiDocumentTypes`. Поиск по
> реестровому номеру региона не требует; поиск по ИНН в машинном канале ЕИС
> требует кэша справочника СПЗ (`MCP_ZAKUPKI_EIS_SPZ_CACHE`) — в публичном
> реестре ЕИС поиск по ИНН работает без него.

### Ограничения текущего поиска

ЕИС принимает текст или реестровый номер в `query`. ИНН заказчика можно указать
отдельно в `customer_inn` для поиска по ИНН. Фильтр `regions` выбирает регион
заказчика. Например, код `66` — Свердловская область. В API ATOMNO можно выбрать
44-ФЗ, 223-ФЗ или оба закона. ЕИС явно отклоняет ОКПД2/КТРУ, цены, ОГРН,
площадку, статус, СМП и диапазоны дат. Поддержка этих фильтров зависит от
возможностей отдельно настроенных коммерческих провайдеров.

Размер страницы ЕИС (`limit`) — только 10, 20 или 50. Он передаётся сайту как
`recordsPerPage`; число разобранных карточек может отличаться, ответ содержит
фактический `page_size`. Токен — десятичный номер страницы от 1 до 2147483647
без пробелов и ведущих нулей. Без токена запрашивается первая страница.
Токен следующей страницы возвращается, когда ЕИС показывает переход к ней.

С ключом ATOMNO поиск и карточки запрашиваются у API при каждом вызове.
В режиме прямого обращения к ЕИС действует локальный кэш.

Для карточки передавайте номер строкой, чтобы сохранить ведущие нули.
Даты без времени возвращаются в `publish_date_only` и
`applications_deadline_date`. Поля `publish_date` и `applications_deadline`
используются, когда источник указывает время. Если ЕИС не указала часовой
пояс, время передаётся без смещения.

## Quick start

### 1. Установка

```bash
# Через uvx (рекомендуется — без установки в систему):
uvx atomno-mcp-zakupki --help

# Через pipx:
pipx install atomno-mcp-zakupki
atomno-mcp-zakupki --version

# В виртуальное окружение проекта:
pip install atomno-mcp-zakupki
```

Опциональный экстра для официального ЕИС-токена (требует сертификат Минфина):

```bash
pip install "atomno-mcp-zakupki[eis-official]"
```

### 2. Конфигурация

Поиск и карточка закупки работают без ключа — источник `zakupki.gov.ru`.
Покупной посредник и SOAP-токен ЕИС не обязательны.

| Переменная | Описание | Где взять |
|---|---|---|
| `MCP_ZAKUPKI_DAMIA_KEY` | API-ключ DaMIA API-Закупки | <https://damia.ru/apizakupki> (free-тариф «Старт» ≈ 100 запросов/мес) |
| `MCP_ZAKUPKI_GOSPLAN_KEY` | API-ключ ГосПлан API v2 | <https://wiki.gosplan.info> (sandbox без регистрации: `fz44test.gosplan.info`) |
| `MCP_ZAKUPKI_NAVODKI_KEY` | API-ключ navodki.ru | <https://navodki.ru> |
| `MCP_ZAKUPKI_EIS_TOKEN` | Токен сервисов отдачи информации ЕИС (личный кабинет) | <https://zakupki.gov.ru/pmd/auth/welcome> |
| `MCP_ZAKUPKI_EIS_CHANNEL` | `token` (по умолчанию) или `system` | — |
| `MCP_ZAKUPKI_EIS_SENDER` | Код системы отправителя (нужен каналу `system`) | «Перечень информационных систем» ЕИС |
| `MCP_ZAKUPKI_EIS_CERT` | Клиентский сертификат (нужен каналу `system`) | Казначейство РФ |
| `MCP_ZAKUPKI_SOLVE_ANUBIS` | Решать PoW-задание Anubis на zakupki.gov.ru | по умолчанию `1` (вкл.) |
| `MCP_ZAKUPKI_API_KEY` | **Pro hosted** — обязателен для `get_customer_history` / `get_supplier_stats` и будущих AI-тулов | <https://atomno-mcp.ru/pricing#zakupki-pro> |
| `MCP_ZAKUPKI_LOG_LEVEL` | DEBUG / INFO / WARNING / ERROR / CRITICAL | по умолчанию `INFO` |
| `MCP_ZAKUPKI_BYOK_DAILY_LIMIT` | Дневной лимит запросов без ключа Atomno. `0` — без лимита (по умолчанию) | — |
| `MCP_ZAKUPKI_CACHE_DB` | Путь к SQLite-кэшу | каталог данных пользователя (`%LOCALAPPDATA%/atomno/` или `~/.local/share/atomno/`) |
| `MCP_ZAKUPKI_PROVIDERS` | Цепочка источников | по умолчанию `eis_public` |
| `MCP_ZAKUPKI_RPS` | Лимит запросов в минуту | по умолчанию `30` |

### 3. Подключение к Cursor

Откройте `~/.cursor/mcp.json` (или `Cursor → Settings → Model Context
Protocol`) и добавьте:

```json
{
  "mcpServers": {
    "zakupki": {
      "command": "uvx",
      "args": ["atomno-mcp-zakupki"],
      "env": {
        "MCP_ZAKUPKI_LOG_LEVEL": "INFO"
      }
    }
  }
}
```

### 4. Подключение к Claude Desktop

`%APPDATA%\Claude\claude_desktop_config.json` (Windows) или
`~/Library/Application Support/Claude/claude_desktop_config.json` (macOS):

```json
{
  "mcpServers": {
    "zakupki": {
      "command": "uvx",
      "args": ["atomno-mcp-zakupki"]
    }
  }
}
```

### 5. Подключение к Cline / Goose / Kiro

Любой MCP-клиент: запустите `atomno-mcp-zakupki` (по умолчанию stdio
транспорт) и пропишите в его конфиге команду запуска.

Для HTTP-режима:

```bash
atomno-mcp-zakupki --transport http --host 127.0.0.1 --port 8765
```

## Примеры

### Утренний мониторинг тендеров

```
[Cursor]: Найди закупки бумаги по 44-ФЗ у заказчиков из Свердловской области.

→ search_tenders(
    query="бумага",
    law_type=["44-fz"],
    regions=["66"],
    limit=20
  )
```

### Карточка тендера

```
[Cursor]: Открой закупку по 223-ФЗ с реестровым номером 32616599714.

→ get_tender(reg_number="32616599714", include_documents=True)
```

### Анализ заказчика (Pro)

```
[Cursor]: Кто такой ИНН 7449023800? Покажи историю закупок за 2 года.

→ get_customer_history(inn="7449023800", period_from="2024-01-01")
← Требуется MCP_ZAKUPKI_API_KEY (hosted Pro).
```

### Подбор кода ОКПД2

```
[Cursor]: Какой ОКПД2 у разработки веб-портала?

→ lookup_okpd2(query="разработка веб-портала", limit=5)
← [{"code":"62.01.11.000","name":"Услуги по проектированию ИС","match":0.94}, ...]
```

## CLI

```text
atomno-mcp-zakupki --help
atomno-mcp-zakupki --version
atomno-mcp-zakupki --check-config
atomno-mcp-zakupki --providers eis_official,eis_public
atomno-mcp-zakupki --log-level DEBUG
atomno-mcp-zakupki --transport http --host 127.0.0.1 --port 8765
atomno-mcp-zakupki --transport sse --port 9000
```

Полный список опций — в `atomno-mcp-zakupki --help`.

## Источники данных

| Источник | Что отдаёт | Когда используется |
|---|---|---|
| **ЕИС, официальный сайт** | Поиск, XML-карточка, карточка организации, реестр недобросовестных | По умолчанию, без ключа |
| **SOAP ЕИС** (`int.zakupki.gov.ru`) | Машинный обмен: извещения, контракты, сводка по объёмам | С токеном сервисов отдачи информации ЕИС |
| **DaMIA / ГосПлан / navodki** | Коммерческие API | Только если явно заданы в `MCP_ZAKUPKI_PROVIDERS` и есть ключ |

Цепочка по умолчанию: `MCP_ZAKUPKI_PROVIDERS=eis_public`.
Если источник не ответил, тулза вернёт типизированную ошибку
`provider_unavailable` или `not_implemented` — не пустой список.

Подробнее о каждом источнике — [docs/providers.md](docs/providers.md).

### Машинный обмен SOAP (ЕИС)

Официальный SOAP-интерфейс ЕИС — аккредитованный канал машинного обмена.
В open-клиенте он реализован как провайдер `eis_official` в двух каналах:

| Канал | Сервис | Доступ | Схемы |
|---|---|---|---|
| `token` (по умолчанию) | `getDocsIP` | текстовый токен сервисов отдачи информации ЕИС | ЕИС **17.0 итерация 2**, 223-ФЗ **16.3** |
| `system` | `getDocsMIS` | клиентский сертификат Минфина + код системы отправителя | те же |

```bash
pip install "atomno-mcp-zakupki[eis-official]"
MCP_ZAKUPKI_PROVIDERS=eis_public,eis_official
MCP_ZAKUPKI_EIS_TOKEN=...        # токен сервисов отдачи информации ЕИС
```

**Для чтения данных сертификат не нужен** — каналу `token` достаточно
текстового токена (не USB-токен ЭП и не сертификат для подписания).

Канал `token` отбирает документы по региону заказчика и дате размещения,
а ключевые слова и прочие фильтры применяет локально; канал `system` умеет
отбор по ИНН, ИКЗ, КБК и ОКПД2 и считает сводку по реестру контрактов.

Методы сервиса, соответствие тулзам и ограничения — в
[docs/eis_official.md](docs/eis_official.md).

### Антибот-защита zakupki.gov.ru (Anubis)

Сайт ЕИС закрыт proof-of-work защитой [Anubis](https://github.com/TecharoHQ/anubis):
вместо страницы приходит задание, которое считает браузер. Клиент сам решает
задание (`sha256` от `randomData + nonce`, `difficulty` ведущих нулей) и
меняет решение на cookie — ровно как это делает штатный браузерный скрипт.
Без этого парсер ЕИС получал бы вместо данных страницу-задание и падал бы
с `parse_error` («ЕИС не вернула распознаваемую страницу результатов поиска»).

Отключить можно переменной `MCP_ZAKUPKI_SOLVE_ANUBIS=0` — тогда запросы
к zakupki.gov.ru будут возвращать `parse_error`, а задание придётся решать
вручную.

## Архитектура (вкратце)

```
AI-клиент (Cursor / Claude / Cline) ──MCP──▶ atomno-mcp-zakupki
                                              │
                                              ├──▶ lookup_okpd2 (offline)
                                              ├──▶ Self-hosted API (search/get)
                                              └──▶ hosted Pro (api.atomno-mcp.ru) — production
```

Все провайдеры реализуют общий `BaseProvider`-интерфейс. Ответы
нормализуются в Pydantic-модели `Tender`, `Customer`, `Document`,
`OrgHistorySummary`.

## Разработка

```bash
git clone https://github.com/atomno-mcp/mcp-zakupki.git
cd mcp-zakupki

python -m venv .venv
source .venv/bin/activate            # Linux/macOS
# .venv\Scripts\activate              # Windows

pip install -e ".[dev]"
pytest -v --cov=src/mcp_zakupki
ruff check src tests
```

### Запуск из исходников, без установки пакета

`run.py` подкладывает `src/` в `sys.path` и запускает сервер — установка
самого пакета не нужна:

```bash
python run.py                      # stdio — для MCP-клиента
python run.py --check-config       # что настроено
python run.py --transport http --host 127.0.0.1 --port 8765
```

Нужны только сторонние зависимости:

```bash
pip install fastmcp httpx pydantic selectolax aiosqlite tenacity
pip install zeep lxml               # если нужен провайдер eis_official
```

То же самое через `PYTHONPATH`:

```bash
PYTHONPATH=src python -m mcp_zakupki.server
```

> **Осторожно:** если в окружении стоит обычная (не editable) установка
> `atomno-mcp-zakupki`, она может перекрыть исходники — сервер запустится
> на старой копии. `run.py` и `PYTHONPATH=src` этому не подвержены;
> `pip install -e .` — тоже.

Подключить такой запуск к MCP-клиенту:

```json
{
  "mcpServers": {
    "zakupki": {
      "command": "python",
      "args": ["C:\\path\\to\\mcp-zakupki\\run.py"]
    }
  }
}
```

### Файл `.env`

При старте сервера читается `.env` — из текущего каталога или из корня
репозитория (путь можно задать явно через `MCP_ZAKUPKI_ENV_FILE`).
Переменные из окружения имеют приоритет: файл их **не** перезаписывает.

```bash
MCP_ZAKUPKI_PROVIDERS=eis_public,eis_official
MCP_ZAKUPKI_EIS_TOKEN=...
MCP_ZAKUPKI_EIS_SENDER=...
```

### Выбор источника данных

Цепочка провайдеров задаётся переменной `MCP_ZAKUPKI_PROVIDERS` или
флагом `--providers` (флаг перекрывает переменную):

```bash
python run.py --providers eis_official,eis_public
```

Порядок важен: первый ответивший побеждает, остальные используются как
fallback. Отдельный вызов можно зафиксировать за источником — у тулзов
`search_tenders`, `get_tender`, `search_documents`, `get_document`,
`get_customer_history`, `get_supplier_stats` есть аргумент `provider`:

```json
{ "name": "get_supplier_stats", "arguments": { "inn": "7707083893", "provider": "eis_official" } }
```

Какие источники настроены — видно в диагностическом тулзе `ping`
(поля `provider_status`, `configured_providers` и `provider_catalog` — там
же перечислены операции сервиса отдачи документов ЕИС, подсистемы и типы
документов) и в `--check-config`.

## Disclaimer

- Сервис **не аффилирован** с Министерством финансов РФ, ФАС, оператором ЕИС
  или конкретными ЭТП.
- Данные берём с официального сайта ЕИС (`zakupki.gov.ru`) по обычным
  публичным адресам, с официальными корневыми сертификатами Минцифры.
- Машинный обмен SOAP требует токен и регистрацию на портале — без этого
  сводка объёмов и статистика поставщика недоступны.
- Используйте на свой риск. Решения о подаче заявок на тендеры — на
  ответственности пользователя.

## Лицензия

[MIT](LICENSE) © 2026 Atomno.

## Семья MCP-серверов atomno

`atomno-mcp-zakupki` — пятый сервер семьи `atomno-mcp-*`:

- [`atomno-mcp-cbr-rates`](https://github.com/atomno-mcp/mcp-cbr-rates) — курсы ЦБ РФ
- [`atomno-mcp-egrul`](https://github.com/atomno-mcp/mcp-egrul) — реквизиты юр.лиц из ЕГРЮЛ
- [`atomno-mcp-fns-check`](https://github.com/atomno-mcp/mcp-fns-check) — налоговая благонадёжность
- [`atomno-mcp-fssp`](https://github.com/atomno-mcp/mcp-fssp) — задолженности и исп. производства (готовится)
- **`atomno-mcp-zakupki`** — *вы здесь*
- [`atomno-mcp-rosreestr`](https://github.com/atomno-mcp/mcp-rosreestr) — недвижимость, кадастр (готовится)
- [`atomno-mcp-sudact`](https://github.com/atomno-mcp/mcp-sudact) — судебная практика (готовится)

Подключите все вместе — и получите полное B2G-досье по тендеру за один промпт.
