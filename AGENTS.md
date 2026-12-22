# AGENTS.md — работа с репозиторием `atomno-mcp-zakupki`

MCP-сервер госзакупок: поиск тендеров на `zakupki.gov.ru`, карточки
закупок и организаций, справочник ОКПД2/КТРУ. Python 3.11+, `fastmcp`,
`httpx`, `pydantic v2`, `selectolax`, `aiosqlite`, `tenacity`.

Этот файл — база знаний для агентов: как устроен код, что можно и что
нельзя менять, как проверять правки.

---

## 1. Быстрый старт

```bash
python -m venv .venv && .venv\Scripts\activate     # Windows
pip install -e ".[dev]"                              # + zeep: -e ".[dev,eis-official]"
python -m pytest -q                                  # тесты
ruff check src tests scripts                         # линтер
atomno-mcp-zakupki --check-config                    # что настроено
```

Запуск сервера **из исходников, без установки пакета**:

```bash
python run.py                    # подкладывает src/ в sys.path
PYTHONPATH=src python -m mcp_zakupki.server
```

Если в окружении стоит обычная (не editable) копия пакета, она перекроет
исходники — тогда сервер молча запустится на старом коде. `run.py` и
`PYTHONPATH=src` от этого защищены.

Тесты не ходят в сеть: сетевые ответы мокаются (`respx`, заглушки SOAP).
Боевые вызовы ЕИС вынесены в отдельный набор —
`tests/test_eis_official_integration.py` (маркер `integration`): запускаются
только по флагу `MCP_ZAKUPKI_RUN_INTEGRATION=1` и требуют токена в `.env`:

```bash
MCP_ZAKUPKI_RUN_INTEGRATION=1 python -m pytest -q -m integration
```

Тесты на сети не мокаются — это осознанно: они проверяют то, чего не видно
в схемах (двухзначность региона, обязательность типа документа, отдачу
архивов по всем подсистемам).

> Файлы с кириллицей нельзя править через `Get-Content` / `Set-Content` в
> PowerShell — они перекодируются и ломают текст. Только UTF-8 aware
> инструменты (write/edit) или Python.

---

## 2. Структура

```
src/mcp_zakupki/
  server.py          — MCP-сервер (fastmcp), регистрация тулзов
  config.py          — AppConfig/ProvidersConfig из env (префикс MCP_ZAKUPKI_)
  context.py         — ServiceContext: кэш + провайдеры + конфиг
  schemas.py         — Pydantic-модели домена (Tender, Customer, ...)
  errors.py          — типизированные исключения (message_ru + details)
  cache.py           — SQLite-кэш поиска и карточек
  search_contract.py — что умеет/не умеет поиск ЕИС (валидация фильтров)
  tools/             — тулзы MCP (тонкий слой над провайдерами)
  providers/         — источники данных
    base.py          — BaseProvider, ProviderCapability, ProviderInfo
    resolver.py      — каскадный fallback по цепочке провайдеров
    http_client.py   — httpx + retry + маппинг ошибок + Anubis
    anubis.py        — proof-of-work защита zakupki.gov.ru
    eis_public.py    — публичные страницы zakupki.gov.ru (по умолчанию)
    eis_official/    — SOAP GetDocsMIS (машинный обмен ЕИС)
      versions.py    — версии схем + манифест
      soap.py        — zeep-клиент, mTLS, SOAP-заголовок organizationTokens
      requests.py    — сборка запросов по схеме ЕИС
      validation.py  — сборка + проверка запроса по официальной XSD
      mapping.py     — разбор ТФФ 44-ФЗ и 223-ФЗ в модели проекта
      archives.py    — скачивание и распаковка архивов ХД
      data/          — приложенные WSDL/XSD + manifest.json
    damia.py, gosplan.py, navodki.py — коммерческие API (BYOK)
docs/                — документация для людей и агентов
scripts/
  sync_eis_schemas.py — пересборка приложенных схем ЕИС
```

---

## 3. Принципы (нарушать нельзя)

1. **Честный отказ вместо пустого ответа.** Если источник не умеет то, что
   просят, — типизированная ошибка с причиной (`ValidationError`,
   `ProviderUnavailableError`), а не ноль, не пустой список и не выдуманные
   данные. Это проверяется тестами.
2. **Типизированные исключения.** Всё, что видит агент, — подкласс
   `McpZakupkiError` с `message_ru` (по-русски) и `details` (структура).
3. **Фильтры не подменяются молча.** Если фильтр источник не поддерживает,
   он отклоняется до HTTP-запроса (`search_contract.py`), а не «примерно
   применяется».
4. **Провайдер возвращает общие модели.** `Tender`, `Customer`,
   `OrgHistorySummary` из `schemas.py` — не формат источника.
5. **Никаких выдуманных данных.** Если поле не удалось получить — оно
   остаётся `None`.

---

## 4. Как добавить провайдера

1. Класс в `providers/<name>.py` наследует `BaseProvider`:
   - `info` → `ProviderInfo(name=..., label=..., capabilities=..., requires_auth=...)`;
   - `is_configured` → есть ли креды;
   - реализовать нужные методы `BaseProvider` (`search_tenders`,
     `get_tender`, `get_customer_history`, `get_supplier_stats`);
   - неподдерживаемые методы оставить с `NotImplementedError` — резолвер
     превратит их в `provider_unavailable`.
2. Зарегистрировать в `providers/resolver.py::_BUILTIN_BUILDERS`.
3. Креды — в `config.py::ProvidersConfig` + чтение env в `from_env`.
4. `provider_status()` — какие источники настроены (для `--check-config`).
5. Тесты: `tests/test_<name>.py`, сеть мокается.

---

## 5. Конфигурация

Все переменные с префиксом `MCP_ZAKUPKI_`, читаются в `config.py`.
Основные:

| Переменная | Назначение |
|---|---|
| `MCP_ZAKUPKI_PROVIDERS` | цепочка провайдеров, по умолчанию `eis_public` |
| `MCP_ZAKUPKI_EIS_TOKEN` / `_SENDER` / `_CERT` / `_CERT_KEY` / `_CERT_PASSWORD` / `_BASE` / `_MODE` | SOAP-канал ЕИС (`eis_official`) |
| `MCP_ZAKUPKI_EIS_SPZ_CACHE` | локальный кэш справочника СПЗ (ИНН → регион и код СПЗ) — нужен для поиска по ИНН в машинном канале |
| `MCP_ZAKUPKI_DAMIA_KEY`, `_GOSPLAN_KEY`, `_NAVODKI_KEY` | коммерческие API |
| `MCP_ZAKUPKI_ATOMNO_API_KEY` | hosted Pro |
| `MCP_ZAKUPKI_BYOK_DAILY_LIMIT` | дневной лимит запросов без ключа Atomno; `0` (по умолчанию) — без лимита |
| `MCP_ZAKUPKI_CACHE_DB`, `_RPS`, `_HTTP_TIMEOUT`, `_USER_AGENT`, `_LOG_LEVEL` | инфраструктура |
| `MCP_ZAKUPKI_SOLVE_ANUBIS` | решать PoW-задание zakupki.gov.ru (по умолчанию `1`) |
| `MCP_ZAKUPKI_ENV_FILE` | путь к `.env` (по умолчанию — CWD или корень репо) |

### Реестры контрактов

Контракты (44-ФЗ) и договоры закупки (223-ФЗ) ведутся в **отдельных
реестрах**, а не среди извещений: `/epz/contract/search/results.html` и
`/epz/contractfz223/search/results.html`. Разметка карточки та же, что у
извещений (`registry-entry__form`), но блоки называются «Заказчик»,
«Контракт»/«Номер договора», а предмет лежит в
`lots-wrap-content__body__val`. Даты — в `data-block` парами
`data-block__title` → `data-block__value` (значение ищется по индексу, а не
по соседству).

Особенности фильтров (проверено на живом ЕИС, неочевидны):

- **Цена — только через точку.** `contractPriceFrom=1000000.00` работает,
  `contractPriceFrom=1000000,00` молча игнорируется (реестр остаётся без
  фильтра).
- **Статус ЕИС на сервере не применяет.** `contractStageList_N`/`statuses_N`
  не сужают выдачу — статус отбирается локально по тексту карточки, при
  этом перебирается несколько страниц (`_STATUS_SCAN_PAGES`).
- **КЛАДР — 11 цифр:** регион `66` → `66000000000`.
- **Даты — `ДД.ММ.ГГГГ`** (`_eis_date`).
- **Отбор по заказчику 44-ФЗ — не поиском по строке.** Поиск по ИНН в
  `searchString` результата не даёт; нужен параметр `customerIdOrg` —
  значение из ссылки «контракты» в карточке организации
  (`_customer_id_org`). В ссылке амперсанды экранированы (`&amp;`), а
  пробелы в наименовании — плюсами, поэтому значение вырезается напрямую
  (`_customer_id_org_value`).

### Термины ЕИС

Мы не придумываем своих терминов: документ ЕИС лежит в **подсистеме**
(`PRIZ`, `RI223`, `RGK`, `RD223`) и имеет **тип** из справочника
`nsiDocumentTypes`. Каталог — `providers/eis_official/subsystems.py`
(подсистемы, типы документов, операции сервиса отдачи). Тулзы:
`search_documents` (поиск по подсистеме) и `get_document` (один документ
по реестровому номеру). Модель — `DocumentCard` в `schemas.py`.

Отбор в машинном канале — теми же операциями, что и в схеме `getDocsIP`:

| Операция | Отбор | Регион нужен? |
|---|---|---|
| `getDocsByReestrNumber` | по реестровому номеру | нет |
| `getDocsByOrgRegion` | по региону заказчика и дате размещения | да, 2 цифры |
| `getEADocs` | по коду СПЗ (`orgOwnerInfo/regNum`) | нет |

- **Регион — ровно 2 цифры** (тип `orgRegionKladrType`): 11-значный КЛАДР
  и текст ЕИС отклоняет кодом 28.
- **Тип документа обязателен** — без него тоже код 28.
- **GUID в `index/id` уникален на запрос** — ЕИС отвечает кодом 31 на
  повтор.
- **Поиск по ИНН требует справочника СПЗ** (`nsiOrganization`: ИНН →
  регион и код СПЗ) — кэш `MCP_ZAKUPKI_EIS_SPZ_CACHE`, первая загрузка
  ~215 МБ (344 части), дальше инкремент (~37 частей).

Значения по умолчанию — в `config.py`, пример — в `.env.example`.

### `.env`, флаги и выбор источника

- `.env` читается один раз при старте (`server.main()` → `env_file.load_env_file()`).
  Переменные из окружения имеют приоритет; файл их не перезаписывает.
  Тесты изолированы через `MCP_ZAKUPKI_ENV_FILE` в `tests/conftest.py`.
- `--providers` перекрывает `MCP_ZAKUPKI_PROVIDERS` (нормализация —
  `config.normalize_provider_chain`).
- Аргумент `provider` у тулзов выбирает источник явно. Он попадает в ключ
  кэша: сводка `eis_public` и сводка `eis_official` — разные записи
  (колонка `source_key` в `cache_org_history`).

---

## 6. Проверка правок

```bash
python -m pytest -q          # весь набор
python -m pytest -q tests/test_eis_official.py
ruff check src tests scripts
python scripts/sync_eis_schemas.py --check   # схемы ЕИС не разъехались с манифестом
```

Минимальные ожидания для PR:

- новый код покрыт тестами;
- тесты не ходят в сеть;
- `ruff check` чистый;
- поведение провайдера описано в `docs/`, изменения — в `CHANGELOG.md`.

---

## 7. Работа со схемами ЕИС

Схемы ЕИС обновляются Минфином. Приложенные к пакету файлы и их версии —
в `providers/eis_official/data/manifest.json` и `versions.py`.

Когда вышла новая версия:

```bash
python scripts/sync_eis_schemas.py --source-fz44 "C:\Work\spbu\44fz" \
                                    --source-fz223 "C:\Work\spbu\223fz"
python -m pytest -q
```

Скрипт сам определит версии по именам каталогов источников и обновит
константы. Подробности — `docs/schemas.md`.

**Проверка запросов по XSD обязательна.** Любой новый вызов сервиса ЕИС
должен проходить через `validation.validate_request(...)` — иначе расхождение
со схемой обнаружится только в бою.

**Фикстуры ТФФ проверяются по схемам.** 223-ФЗ — `tests/test_eis_official.py::Test223Schema`
(валидация по `purchase.xsd`). Для 44-ФЗ фикстуры проверяются по
`fcsIntegration.xsd` из исходного набора схем (в пакет он не входит).

---

## 8. Известные особенности, о которые спотыкаются

- **Anubis.** `zakupki.gov.ru` отдаёт proof-of-work задание вместо страниц.
  Без `providers/anubis.py` парсер падает с `parse_error`.
- **Два канала ЕИС.** `token` — сервис `getDocsIP` для физлиц и ИП: доступ
  по **текстовому токену** в SOAP-заголовке `individualPerson_token`,
  сертификат не нужен. `system` — `getDocsMIS` для интеграторов: сертификат
  + код системы отправителя. Переключается `MCP_ZAKUPKI_EIS_CHANNEL`.
- **У карточки `index` в `getDocsIP` нет поля `sender`** (в `getDocsMIS` —
  есть). Не переносить sender в запросы канала токена.
- **Корень `contract` есть в обоих форматах** (44-ФЗ и 223-ФЗ) — вид
  документа определяется по namespace, см. `mapping.document_kind`.
- **Документы 44-ФЗ обёрнуты в `export`** (`oos/export/1`); и обёртка, и
  сам документ в этом namespace — различать по локальному имени
  (`mapping._document_root`). У `epNotificationEZK2020`/`contract` данные
  лежат ещё и в обёртке `data` (`mapping._payload_root`).
- **Хосты ЕИС разные по каналам:** `int.zakupki.gov.ru` — доступ по токену,
  без клиентского сертификата; `int44.zakupki.gov.ru` — mTLS, без
  сертификата рвёт соединение. База выбирается по каналу
  (`config.DEFAULT_EIS_BASE_TOKEN` / `_SYSTEM`).
- **В архиве 223-ФЗ несколько версий извещения**
  (`purchaseNotice_<номер>_<версия>_*.xml`) — берётся последняя.
- **Раскладка 44-ФЗ различается по типам документов:** в `epNotificationEZK2020`
  блоки лежат прямо в `data`, в `epNotificationEF2020` — вложены в
  `notificationInfo`. Разбор ищет оба варианта.
- **`xs:gYear` в zeep** (канал `system`): `yearNumber` — это пара
  `(год, часовой пояс)`, а не целое число. См. `requests._gyear`.
- **`isHidden` в `getNsi`** имеет `fixed="true"` — для публичных справочников
  его не нужно указывать.
- **Порядок элементов в ТФФ 223-ФЗ** строгий (`guid`, `createDateTime`,
  `name`, `customer`, `placer`, …), а часть блоков лежит в namespace
  `http://zakupki.gov.ru/223fz/types/1`. Ошибки порядка ловит валидация по XSD.
- **С 13.03.2026** ЕИС ждёт от клиента полную цепочку сертификата
  (клиентский → промежуточный → корневой): в PEM с сертификатом должен
  быть промежуточный.
- **Сертификат ЕИС — только RSA.** ГОСТ Р 34.10-2001/2012 не принимаются
  (и OpenSSL их не грузит: `EE_KEY_TOO_SMALL`). Диагностика — в
  `providers/eis_official/cert.py`, вызывается до сетевого вызова
  (`EisSoapClient.preflight`).
- **Для ГОСТ-сертификата — stunnel из КриптоПро CSP** как локальный
  прокси: `MCP_ZAKUPKI_EIS_PROXY`. Путь сервиса сохраняется, архивы
  переписываются на локальный адрес.
- **zeep синхронный** — вызовы оборачиваются в `asyncio.to_thread`.
- **httpx `URL.netloc` возвращает `bytes`** — для origin используется
  `url.host` (см. `http_client._origin_of`).

---

## 9. Где что искать

| Вопрос | Файл |
|---|---|
| Какие тулзы есть | `src/mcp_zakupki/tools/`, `server.py` |
| Что возвращает тулза | `src/mcp_zakupki/schemas.py` |
| Почему ошибка | `src/mcp_zakupki/errors.py`, `details` в ответе |
| Как устроен fallback | `src/mcp_zakupki/providers/resolver.py` |
| Что умеет поиск ЕИС | `src/mcp_zakupki/search_contract.py` |
| Как устроен SOAP ЕИС | `docs/eis_official.md` |
| Версии схем | `docs/schemas.md` |
| Поведение провайдеров | `docs/providers.md` |
