# Провайдер `eis_official` — официальный машинный обмен ЕИС (SOAP)

Провайдер работает через сервис отдачи документов ЕИС. Есть **два канала**:

| Канал | Сервис | Доступ | Кому подходит |
|---|---|---|---|
| `token` (по умолчанию) | `getDocsIP` на `int.zakupki.gov.ru` | **текстовый токен** в SOAP-заголовке `individualPerson_token` | Физлицу и ИП с саморегистрацией в ЕИС |
| `system` | `getDocsMIS` на `int44.zakupki.gov.ru` | клиентский сертификат + код системы отправителя | Аккредитованному интегратору |

- **Схемы:** ЕИС **17.0 итерация 2** (44-ФЗ) и 223-ФЗ **16.3**.
- **Экстра:** `pip install "atomno-mcp-zakupki[eis-official]"` (тянет `zeep`).

> **Для чтения данных сертификат не нужен.** Канал `token` работает с
> текстовым токеном сервисов отдачи информации ЕИС — это не USB-токен ЭП
> и не сертификат для подписания документов (п. 2.9.17 Альбома ТФФ:
> «Сервис отдачи документов … для физических лиц и индивидуальных
> предпринимателей (с доступом после саморегистрации)»).

> **Хосты разные.** `int.zakupki.gov.ru` отвечает по токену и клиентского
> сертификата не требует; `int44.zakupki.gov.ru` требует mTLS и без
> сертификата рвёт соединение. Поэтому база выбирается по каналу; если
> задана `MCP_ZAKUPKI_EIS_BASE`, она используется как есть.

---

## 1. Что нужно для работы

| Переменная | Смысл | Канал |
|---|---|---|
| `MCP_ZAKUPKI_EIS_TOKEN` | Текстовый токен сервисов отдачи информации ЕИС (личный кабинет). В SOAP-заголовке `individualPerson_token`; при скачивании архива — в HTTP-заголовке `individualPerson_token` | оба |
| `MCP_ZAKUPKI_EIS_CHANNEL` | `token` (по умолчанию) или `system` | — |
| `MCP_ZAKUPKI_EIS_SENDER` | Код системы отправителя (ЕИС сверяет его с сертификатом) | `system` |
| `MCP_ZAKUPKI_EIS_CERT` | Клиентский сертификат внешней системы (PEM или DER `.cer`) | `system` |
| `MCP_ZAKUPKI_EIS_CERT_KEY` | Отдельный приватный ключ | `system` |
| `MCP_ZAKUPKI_EIS_CERT_PASSWORD` | Пароль PKCS#12 | `system` |
| `MCP_ZAKUPKI_EIS_BASE` | Корень интеграции ЕИС | — |
| `MCP_ZAKUPKI_EIS_MODE` | `PROD` (по умолчанию) или `TEST` | — |
| `MCP_ZAKUPKI_EIS_PROXY` | Локальный TLS-прокси (stunnel из КриптоПро CSP) — см. ниже | `system` |
| `MCP_ZAKUPKI_PROVIDERS` | Добавьте `eis_official` в цепочку | — |

Канал `token`:

```bash
MCP_ZAKUPKI_PROVIDERS=eis_public,eis_official
MCP_ZAKUPKI_EIS_TOKEN=<токен сервисов отдачи информации ЕИС>
```

Настройки удобно держать в `.env` в корне репозитория — сервер читает его
при старте (переменные из окружения имеют приоритет).

### Как проверить, что канал работает

1. `python run.py --check-config` → `eis_channel: token`, `eis_official configured`.
2. `python run.py --providers eis_official --check-config` → цепочка только
   из одного провайдера.
3. В MCP-инспекторе: тулз `ping` → `provider_status.eis_official = true`.
4. Прямой вызов источника:

```json
{ "name": "get_tender",
  "arguments": { "reg_number": "0321200001026005946", "provider": "eis_official" } }
```

Типичные результаты:

| Ответ | Значит |
|---|---|
| `not_found` | ЕИС не отдала архив с таким извещением |
| `auth_failed` | токен не принят (проверьте, что он выдан для сервисов отдачи) |
| `provider_unavailable` | сервис недоступен или архив не скачался |
| `invalid_input` | фильтр не поддерживается каналом |

---

## 2. Методы сервиса

### Канал `token` — `getDocsIP`

| Операция | Что делает | Где используется |
|---|---|---|
| `getDocsByOrgRegion` | Архив публичных документов за регион заказчика (КЛАДР) и дату размещения | `search_tenders`, `search_documents` |
| `getDocsByReestrNumber` | Архив публичных документов по реестровому номеру | `get_tender`, `get_document`, `search_documents` |
| `getEADocs` | Документы по организации-владельцу (код СПЗ) и по реестровому номеру контракта | задел |
| `getNsi` | Справочники ЕИС (НСИ) | кэш справочника СПЗ (`nsiOrganization`) |
| `getPreparedPart`, `getDocSignaturesByUrl` | Готовые части архивов, подписи | не используются |

Полный каталог операций с параметрами отбора отдаёт тулз `ping` в поле
`provider_catalog` — там же перечислены подсистемы и типы документов.

Отбор документа:

| Закон | `subsystemType` | Тип документа |
|---|---|---|
| 44-ФЗ | `PRIZ` | `documentType44=epNotificationEF2020` |
| 223-ФЗ | `RI223` | `documentType223=purchaseNotice` |

### Подсистемы и типы документов

| Подсистема | Что хранит | Типы (публично распространяемые) |
|---|---|---|
| `PRIZ` | размещённые документы 44-ФЗ | `epNotificationEF2020`, `epNotificationEZK2020`, `epNotificationEZT2020`, `epNotificationEOK2020`, `epNotificationCancel`, `epProtocolEF2020Final`, `epProtocolEZK2020Final`, `epProtocolEZT2020Final`, `epProtocolEOK2020Final`, `epProtocolCancel`, `epProtocolDeviation`, `epProtocolEvasion` |
| `RI223` | размещённые документы 223-ФЗ | `purchaseNotice` |
| `RGK` | реестр контрактов 44-ФЗ | `contract`, `contractProcedure`, `contractCancel`, `contractProcedureCancel`, `contractAvailableForElAct` |
| `RD223` | реестр договоров закупки 223-ФЗ | `contract` |

Типы взяты из справочника `nsiDocumentTypes` — фильтр
`isDistributedPublicly = true`. Копия — в `providers/eis_official/subsystems.py`.

### Канал `system` — `getDocsMIS`

| Операция | Что делает | Где используется |
|---|---|---|
| `getDocsParticular` | Поиск размещённых контрактов/договоров по ИНН, ИКЗ, КБК, ОКПД2 и периоду | `search_tenders`, `get_customer_history`, `get_supplier_stats` |
| `getPublicDocsByReestrNumber` | Публичные документы по реестровому номеру | `get_tender` |
| `getAnalyticalReports` | Аналитические отчёты подсистемы мониторинга | задел для сводок |
| `getNsi` | Справочники ЕИС | задел |

### Как ответ превращается в данные

ЕИС не отдаёт документы сразу: сервис возвращает **ссылки на архивы**
(`archiveUrl`) в хранилище документов. Провайдер:

1. скачивает архив (zip) по ссылке — в канале `token` с токеном в
   HTTP-заголовке `individualPerson_token`;
2. распаковывает XML-документы ТФФ;
3. разбирает их в общие модели (`Tender`, `ContractFacts`).

Поддерживаемые корни документов:

| Формат | Namespace | Корни |
|---|---|---|
| 44-ФЗ | `http://zakupki.gov.ru/oos/export/1` | `epNotificationEF2020`, `epNotificationEZK2020`, `epNotificationEZT2020`, `epNotificationEZP`, `epNotificationEZakK` |
| 44-ФЗ | `http://zakupki.gov.ru/oos/integration/1` | те же корни (старый формат выгрузки) |
| 44-ФЗ | `http://zakupki.gov.ru/oos/EPtypes/1` | поля `commonInfo`, `notificationInfo`, `purchaseResponsibleInfo` |
| 223-ФЗ | `http://zakupki.gov.ru/223fz/purchase/1` | `purchaseNotice` |
| 223-ФЗ | `http://zakupki.gov.ru/223fz/contract/1` | `contract` |

> **Обратите внимание на три вещи:**
>
> 1. Корень `contract` есть в **обоих** форматах — вид документа
>    определяется по паре «имя корня + namespace» (`mapping.document_kind`).
> 2. Документы 44-ФЗ приходят **обёрнутыми в `export`**
>    (`http://zakupki.gov.ru/oos/export/1`), причём и обёртка, и сам документ
>    в этом namespace — различаем их по локальному имени.
> 3. У части документов (`epNotificationEZK2020`, `contract`) данные лежат
>    ещё и в обёртке `data`.

Реальная раскладка `epNotificationEF2020` (снята с боевого архива ЕИС):

```
export
└── epNotificationEF2020
    ├── commonInfo/          purchaseNumber, docNumber, publishDTInEIS, href,
    │                        placingWay/{code,name}, ETP/{code,name},
    │                        purchaseObjectInfo
    ├── purchaseResponsibleInfo/
    │   ├── responsibleOrgInfo/  fullName, shortName, INN, KPP, factAddress
    │   └── responsibleInfo/     contactEMail, contactPhone
    ├── notificationInfo/
    │   ├── contractConditionsInfo/maxPriceInfo/maxPrice
    │   ├── procedureInfo/collectingInfo/{startDT, endDT}
    │   └── purchaseObjectsInfo/.../purchaseObject/KTRU/OKPD2/{code,name}
    ├── attachmentsInfo/attachmentInfo/  fileName, fileSize, url
    └── printFormInfo/        url, signature
```

В архиве 223-ФЗ лежат несколько версий одного извещения
(`purchaseNotice_<номер>_<версия>_*.xml`) — берётся только последняя.

---

## 3. Соответствие MCP-тулзов и операций ЕИС

### `search_tenders`

**Канал `token`.** ЕИС отдаёт архив за регион-день, поэтому:

| Что просит пользователь | Что уходит в ЕИС |
|---|---|
| `regions` | `getDocsByOrgRegion` с `orgRegion` (КЛАДР) — **обязателен** |
| `publish_date_from` / `publish_date_to` | период отбора: по одному запросу на день |
| `law_type` | `subsystemType` + тип документа (`PRIZ`/`RI223`) |
| `query`, `customer_inn`, цены, ОКПД2/КТРУ, статус | применяются **локально** к полученным документам |

Регион обязателен — без него отбор невозможен. Максимум 30 запросов
архивов за вызов (регион × день × закон).

**Канал `system`.** Отбор по ИНН, ИКЗ, КБК, ОКПД2 и периоду.

**Не поддерживается (честный отказ `ValidationError`):** полнотекстовый
поиск в канале `system`, фильтр по регионам в канале `system`, фильтр по
ценам в канале `system`, ОГРН.

### `get_tender`

`getDocsByReestrNumber` (канал `token`) или `getPublicDocsByReestrNumber`
(канал `system`) → архив → разбор извещения ТФФ.
Для 44-ФЗ (19–21 цифра) — `PRIZ`, для 223-ФЗ (11 цифр) — `RI223`.

### `search_documents` / `get_document`

Единая точка входа в документы ЕИС — в терминах самой ЕИС: подсистема
(`PRIZ`/`RI223`/`RGK`/`RD223`), тип документа (`documentType`), реестровый
номер, регион, период.

| Что просит пользователь | Что уходит в ЕИС |
|---|---|
| `reg_number` | `getDocsByReestrNumber` — **регион не нужен** |
| `region` + `publish_date_from`/`publish_date_to` | `getDocsByOrgRegion`, по одному запросу на день |
| `customer_inn` | регион берётся из справочника СПЗ, дальше — как выше |
| `subsystem` | `subsystemType` |
| `document_type` | `documentType44` / `documentType223` |
| `query`, `customer_inn`, цены, статус | применяются **локально** к полученным документам |

Три вещи, которые важно знать (проверено на живом ЕИС):

1. **Регион — ровно 2 цифры.** Тип `orgRegionKladrType` ограничен длиной 2;
   11-значный КЛАДР (`77000000000`) и текст («Москва») ЕИС отклоняет
   кодом 28.
2. **Тип документа обязателен.** Без него — тоже код 28: «Ошибка валидации
   полученного запроса по интеграционной схеме».
3. **Поиск по ИНН в машинном канале требует справочника СПЗ.** Отбор идёт
   по региону, а регион заказчика лежит в `nsiOrganization` (ИНН → код СПЗ
   и регион). Справочник складывается в локальный SQLite-кэш
   (`MCP_ZAKUPKI_EIS_SPZ_CACHE`): первый запуск берёт выгрузку целиком
   (344 части, ~215 МБ), дальше — ежедневный инкремент (≈37 частей).
   Без кэша по ИНН работает публичный реестр ЕИС (`provider=eis_public`).

### Ссылка на архив и «не собран»

ЕИС отдаёт не документы, а **ссылки на архивы** (`archiveUrl`): архив
(`compound`) собирается в хранилище асинхронно, и ссылка приходит раньше,
чем сборка закончилась. Поэтому HTTP 404 на ссылке означает «ещё не
готово», а не «нет такого»:

* запрос повторяется (до трёх попыток, `archives.ARCHIVE_RETRIES`);
* если архив всё же не отдался — поиск продолжается с других архивов, а
  `not_found` ставится только когда документ не найден нигде;
* номер в ответе — тот, по которому просили. У сокращённого договора
  закупки 223-ФЗ (`contractCutted`) номер **внутри** документа отличается
  от номера архива — исходный лежит в поле `document_reg_number`.

### `get_customer_history` / `get_supplier_stats`

| Канал | Источник | Что считаем |
|---|---|---|
| `system` | `getDocsParticular` → реестр контрактов | контракты, объёмы, средние, помесячно, топ ОКПД2 |
| `token` | `getDocsByOrgRegion` → извещения | число и суммы найденных закупок; `coverage=identity` |

Сводка по извещениям — это **не** сводка по исполненным контрактам: суммы
это начальная (максимальная) цена закупки. Это указано в поле
`limitations` ответа.

---

## 4. Формат запросов (по схеме ЕИС)

Каждый запрос начинается с индексной карточки пакета. В канале `token` у
карточки **нет поля `sender`** (в схеме `getDocsIP` его не предусмотрено) —
это отличие от канала `system`.

```xml
<index>
  <id>…GUID…</id>
  <createDateTime>2026-12-21T10:00:00+00:00</createDateTime>
  <mode>PROD</mode>
</index>
```

Отбор канала `token` (регион + дата):

```xml
<selectionParams>
  <orgRegion>77</orgRegion>
  <subsystemType>PRIZ</subsystemType>
  <documentType44>epNotificationEF2020</documentType44>
  <periodInfo><exactDate>2026-11-03</exactDate></periodInfo>
</selectionParams>
```

Сборка запросов — `requests.py`, проверка по официальной XSD —
`validation.py`:

```python
from mcp_zakupki.providers.eis_official.validation import validate_request

xml = validate_request("getDocsByOrgRegion", request, channel="token")
```

Тесты в `tests/test_eis_official.py` прогоняют все операции через эту
проверку — если Минфин обновит схему и набор полей изменится, тесты
упадут до боевого вызова.

---

## 5. Канал `system`: сертификат и TLS

### Требования к сертификату (п. 2.19 Альбома ТФФ)

* КЭП по 63-ФЗ, выданная УЦ Федерального казначейства (или иным
  аккредитованным УЦ). Сертификаты по ГОСТ Р 34.10-2001 запрещены.
* В `Key Usage` обязательно `keyEncipherment` **и** `dataEncipherment` —
  то есть **RSA**: ГОСТ-сертификаты ЕИС не принимает (и OpenSSL их не грузит:
  `EE_KEY_TOO_SMALL`).
* Сертификат должен принадлежать **организации — системе отправителя**,
  а не физическому лицу.
* **С 13.03.2026** ЕИС принимает корни сама, а цепочку
  «клиентский → промежуточный → корневой» строит и передаёт клиент.
  Поэтому в `MCP_ZAKUPKI_EIS_CERT` (PEM) должен лежать **промежуточный
  сертификат** вместе с ключом; для `.pfx` цепочка внутри контейнера.

#### Проверка сертификата до сетевого вызова

`python run.py --check-config` (и тулз `ping`) печатают вердикт по
сертификату — до того, как ЕИС разорвёт соединение:

```
  client_cert:          C:\certs\eis.pfx (PKCS#12)
    subject:            CN=АО «Ромашка»
    issuer:             CN=УЦ Федерального казначейства
    algorithm:          RSA
    valid:              2026-05-04 .. 2027-08-04
    key_usage:          keyEncipherment, dataEncipherment
    вердикт:            сертификат пригоден для ЕИС
```

Если что-то не так — перечисляются конкретные причины: «приватный ключ не
задан», «ГОСТ Р 34.10-2012 не поддерживается», «издатель — не УЦ ФК»,
«срок действия истёк». Тот же разбор отдаётся в ответе тулзы как
`configuration_error` — вместо бесполезного «Connection reset».

Поддерживаются файлы **PEM** и **DER** (`.cer`): DER автоматически
конвертируется в PEM рядом с исходником.

#### Локальный TLS-прокси: stunnel из КриптоПро CSP

Если сертификат ГОСТ (RSA его не грузит) или ключ лежит в контейнере CSP —
TLS берёт на себя **stunnel из КриптоПро CSP 5.0**, а приложение говорит с
ним обычным HTTP. Криптографию делает CSP, приложению ключ не нужен.

```
MCP-клиент → MCP-сервер → http://127.0.0.1:8843 (stunnel) → TLS(mTLS) → ЕИС
```

Конфигурация stunnel (`stunnel.conf`, в формате КриптоПро):

```ini
; Сторона клиента: локальный HTTP -> удалённый TLS с сертификатом из CSP
client = yes
accept = 127.0.0.1:8843
connect = int44.zakupki.gov.ru:443

; Сертификат из хранилища Windows (выбор зависит от версии CSP:
; отпечаток или серийный номер — сверьтесь с документацией КриптоПро
; для своей версии CSP)
cert = <отпечаток или серийный номер сертификата>

verify = 0
```

Имя сертификата можно посмотреть так:

```powershell
Get-ChildItem Cert:\CurrentUser\My | Select-Object Subject, Thumbprint, NotAfter
```

Запуск и проверка:

```powershell
cprocsp-stunnel.exe stunnel.conf
python run.py --check-config      # -> eis_proxy: http://127.0.0.1:8843
```

В приложении достаточно одной переменной:

```bash
MCP_ZAKUPKI_EIS_PROXY=http://127.0.0.1:8843
```

Что происходит при этом:

- SOAP-запрос уходит на `http://127.0.0.1:8843/eis-integration/services-mis/getDocsMis`
  — путь сервиса сохраняется, stunnel пересылает его удалённому хосту;
- TLS и клиентский сертификат предъявляет stunnel, приложение работает
  без сертификата и без `MCP_ZAKUPKI_EIS_CERT`;
- **архивы документов** (`archiveUrl` с `int44.zakupki.gov.ru/dstore/…`)
  тоже переписываются на локальный адрес и качаются через прокси;
- если прокси не слушает — тулза отдаёт `configuration_error` с понятным
  текстом, а не молчаливый обрыв соединения.

---

## 6. Ошибки

| Ситуация | Ошибка |
|---|---|
| Нет токена (канал `token`) | `configuration_error` с пояснением |
| Нет токена или кода отправителя (канал `system`) | `provider_unavailable` с пояснением, что не хватает |
| Сертификат не тот / нет ключа / ГОСТ вместо RSA | `configuration_error` с перечнем причин (см. «Проверка сертификата») |
| ЕИС не признала токен или сертификат | `auth_failed` |
| Сервис недоступен, таймаут | `provider_unavailable` |
| Ответ не соответствует схеме | `parse_error` |
| Документ не найден | `not_found` |
| Фильтр не поддерживается каналом | `invalid_input` |

---

## 7. Ограничения каналов

Это ограничения самой ЕИС, а не реализации.

**Канал `token`:**

1. Отбор — по региону и дате, без полнотекстового поиска на стороне ЕИС.
2. Ключевые слова, заказчик, цена и статусы применяются локально к
   полученному архиву: «найдено» означает «нашлось в архиве региона за
   период».
3. Один запрос — один регион-день; за вызов не больше 30 архивов.
4. Сводки строятся по извещениям, а не по исполненным контрактам.

**Канал `system`:**

1. Нет полнотекстового поиска: отбор по ИНН, ИКЗ, КБК, ОКПД2 и периоду.
2. Период — месяц или дата; год разбивается на 12 запросов.
3. Нет постраничной выдачи — ЕИС отдаёт всё сразу, страницы режутся локально.
4. Нужны аккредитация, сертификат и код системы отправителя.

---

## 8. Версии схем и пересборка

Текущие версии — в `providers/eis_official/versions.py`
(`FZ44_SCHEMA_VERSION`, `FZ44_SCHEMA_ITERATION`, `FZ223_SCHEMA_VERSION`),
они же лежат в `data/manifest.json` вместе с sha256 каждого файла.

Когда Минфин выпустит новую версию схем:

```bash
# 1. пересобрать приложенные схемы и обновить константы версий
python scripts/sync_eis_schemas.py \
    --source-fz44 "C:\Work\spbu\44fz" \
    --source-fz223 "C:\Work\spbu\223fz"

# 2. убедиться, что всё сходится
python scripts/sync_eis_schemas.py --check

# 3. прогнать тесты — запросы проверяются по новой XSD
python -m pytest -q
```

Подробности — в [schemas.md](schemas.md).
