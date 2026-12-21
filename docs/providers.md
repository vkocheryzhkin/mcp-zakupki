# Источники данных (провайдеры)

Сервер строит цепочку источников из `MCP_ZAKUPKI_PROVIDERS` (по умолчанию
`eis_public`) и обходит её при каждом MCP-вызове. Первый, кто ответил,
побеждает; при `AuthFailedError` / `RateLimitedError` / `ParseError` /
`ProviderUnavailableError` резолвер переходит к следующему.

| Провайдер | Что даёт | Когда доступен | Документация |
|---|---|---|---|
| `eis_public` | Поиск, XML-карточка извещения, карточка организации, статус в реестре недобросовестных поставщиков | Всегда, без ключа | — (см. README) |
| `eis_official` | Машинный обмен ЕИС (SOAP): контракты и договоры, сводка по объёмам, выборка по ИНН/ИКЗ/ОКПД2/КБК | Токен организации + код отправителя + сертификат Минфина | [eis_official.md](eis_official.md) |
| `damia` | API-Закупки DaMIA | Ключ `MCP_ZAKUPKI_DAMIA_KEY` | — |
| `gosplan` | ГосПлан API v2 | Ключ `MCP_ZAKUPKI_GOSPLAN_KEY` | — |
| `navodki` | navodki.ru | Ключ `MCP_ZAKUPKI_NAVODKI_KEY` | — |
| hosted Pro | Тот же API, что и `api.atomno-mcp.ru` | `MCP_ZAKUPKI_ATOMNO_API_KEY` | — |

## Выбор источника

- **Ничего не настроено** → работает только `lookup_okpd2` (локальный
  справочник ОКПД2/КТРУ), сетевые тулзы вернут `provider_unavailable`.
- **`eis_public`** → официальный сайт ЕИС: подходит для поиска по тексту и
  открытой карточки закупки.
- **`eis_official`** → машинный обмен: нужен, когда нужны данные, которых
  нет на сайте, — реестр контрактов, сводка по поставщику, выборка по
  ИНН или ОКПД2.

Оба еис-провайдера можно совмещать:

```bash
MCP_ZAKUPKI_PROVIDERS=eis_public,eis_official
```

Порядок важен: первый ответивший побеждает, остальные — fallback.
Ошибка `NotFoundError` прерывает цепочку (источник ответил «нет такого»),
а `AuthFailedError` / `RateLimitedError` / `ParseError` /
`ProviderUnavailableError` — переводят к следующему.

### Явный выбор источника в вызове

У тулзов `search_tenders`, `get_tender`, `get_customer_history`,
`get_supplier_stats` есть аргумент `provider` — источник фиксируется на
один вызов, без цепочки:

```json
{ "name": "get_supplier_stats", "arguments": { "inn": "7707083893", "provider": "eis_official" } }
```

Неизвестное имя → `invalid_input` со списком допустимых. Провайдер, которого
нет в цепочке, → `invalid_input` с подсказкой, как его добавить.

Сводки разных провайдеров кэшируются раздельно: `provider` входит в ключ
кэша, поэтому сводка `eis_public` не подменяет сводку `eis_official`.

### Цепочка без правки окружения

```bash
python run.py --providers eis_official,eis_public     # флаг перекрывает MCP_ZAKUPKI_PROVIDERS
```

### Что настроено

```bash
python run.py --check-config
```

```
  provider_chain:      eis_public,eis_official
  env_file:            загружено переменных: 5
  providers:
    eis_public       configured
    eis_official     configured
```

То же показывает тулз `ping` (поля `provider_status` и
`configured_providers`) — удобно в MCP-инспекторе.

## Что каждый провайдер умеет

| Capability | `eis_public` | `eis_official` | Коммерческие |
|---|---|---|---|
| `SEARCH` | да (по тексту) | да (по ИНН / ИКЗ / ОКПД2, без текста) | да |
| `TENDER_DETAILS` | да | да | да |
| `CONTRACTS` | да (публичные реестры) | да (регион + дата, `RGK`/`RD223`) | да |
| `CUSTOMER_HISTORY` | частично (карточка + РНП) | да (контракты, объёмы) | да |
| `SUPPLIER_STATS` | нет — честный отказ | да (контракты поставщика) | да |

Честный отказ важнее пустого ответа: если источник не умеет то, что
просят, тулза возвращает типизированную ошибку с причиной, а не ноль.

## Контракты и договоры закупки

Контракты ведутся в **отдельных реестрах**, а не среди извещений:

| Закон | Реестр | Адрес |
|---|---|---|
| 44-ФЗ | Реестр контрактов | `zakupki.gov.ru/epz/contract/search/results.html` |
| 223-ФЗ | Реестр договоров закупки | `zakupki.gov.ru/epz/contractfz223/search/results.html` |

Тулз `get_contracts` ищет по ИНН/ОГРН заказчика или реестровому номеру
(источник `eis_public`) и возвращает карточки с заказчиком, предметом,
ценой, датой заключения, сроком исполнения и статусом.

Машинный канал (`eis_official`) отдаёт те же данные из подсистем `RGK`
(44-ФЗ) и `RD223` (223-ФЗ), но отбор идёт **по региону и дате** — ИНН и
реестровый номер фильтруются локально.

## Антибот-защита zakupki.gov.ru

Сайт ЕИС закрыт proof-of-work защитой Anubis: без решения задания вместо
страниц приходит HTML-задание, и парсер падал бы с `parse_error`. Клиент
решает задание сам (как это делает штатный браузерный скрипт) — см.
`providers/anubis.py`. Отключается `MCP_ZAKUPKI_SOLVE_ANUBIS=0`.
