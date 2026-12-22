"""Провайдер официального машинного обмена ЕИС (SOAP GetDocsMIS).

Проверяем без сети: сборку запросов по схеме ЕИС, разбор документов ТФФ
44-ФЗ и 223-ФЗ и поведение провайдера на типовых отказах.
"""

from __future__ import annotations

import io
import zipfile

import pytest

from mcp_zakupki.config import AppConfig
from mcp_zakupki.errors import NotFoundError, ProviderUnavailableError, ValidationError
from mcp_zakupki.providers.eis_official import (
    EisOfficialProvider,
    archives,
    mapping,
    versions,
)
from mcp_zakupki.providers.eis_official import requests as req
from mcp_zakupki.schemas import DocumentSearchFilter, LawType, Platform, TenderSearchFilter

SENDER = "TEST-SYSTEM"

# --- фикстуры ТФФ ----------------------------------------------------------

NOTICE_44 = """<?xml version="1.0" encoding="UTF-8"?>
<epNotificationEZK2020 xmlns="http://zakupki.gov.ru/oos/integration/1">
  <data>
    <id>123456</id>
    <commonInfo>
      <purchaseNumber>0321200001026005946</purchaseNumber>
      <publishDTInEIS>2026-11-21T09:15:00+03:00</publishDTInEIS>
      <href>https://zakupki.gov.ru/epz/order/notice/zk20/view/common-info.html?regNumber=0321200001026005946</href>
    </commonInfo>
    <purchaseObjectInfo>Поставка расходных материалов</purchaseObjectInfo>
    <responsibleOrgInfo>
      <INN>3666159455</INN>
      <KPP>366601001</KPP>
      <shortName>МИНЗАКАЗ ВО</shortName>
      <fullName>МИНИСТЕРСТВО ЗАКУПОК ВОРОНЕЖСКОЙ ОБЛАСТИ</fullName>
    </responsibleOrgInfo>
    <contractConditionsInfo>
      <maxPriceInfo>
        <maxPrice>58540.00</maxPrice>
        <currency>RUB</currency>
      </maxPriceInfo>
    </contractConditionsInfo>
    <procedureInfo>
      <collectingInfo>
        <startDT>2026-11-22T09:00:00+03:00</startDT>
        <endDT>2026-11-30T09:00:00+03:00</endDT>
      </collectingInfo>
      <summarizingDate>2026-12-01</summarizingDate>
    </procedureInfo>
    <purchaseObjectsInfo>
      <purchaseObject>
        <OKPD2><code>26.20.11.000</code></OKPD2>
        <KTRU><code>26.20.11.000-1</code></KTRU>
      </purchaseObject>
    </purchaseObjectsInfo>
  </data>
</epNotificationEZK2020>
"""

NOTICE_223 = """<?xml version="1.0" encoding="UTF-8"?>
<purchaseNotice xmlns="http://zakupki.gov.ru/223fz/purchase/1"
                xmlns:t="http://zakupki.gov.ru/223fz/types/1">
  <t:header>
    <t:guid>6a1f0f16-1a54-4a6e-9f2b-1f0c2c6a9d31</t:guid>
    <t:createDateTime>2026-12-03T09:00:00+03:00</t:createDateTime>
  </t:header>
  <body>
    <item>
      <t:guid>0f2e3b5a-9d31-4c2a-8f77-4a1b2c3d4e5f</t:guid>
      <purchaseNoticeData>
        <guid>1b2c3d4e-5f60-4718-9a2b-3c4d5e6f7081</guid>
        <createDateTime>2026-12-03T09:00:00+03:00</createDateTime>
        <registrationNumber>32616708029</registrationNumber>
        <name>Поставка медицинского оборудования (риноскоп)</name>
        <customer>
          <t:mainInfo>
            <t:fullName>ФЕДЕРАЛЬНОЕ ГОСУДАРСТВЕННОЕ БЮДЖЕТНОЕ УЧРЕЖДЕНИЕ</t:fullName>
            <t:shortName>ФГБОУ ВО ЧГМА</t:shortName>
            <t:inn>7536010483</t:inn>
            <t:kpp>753601001</t:kpp>
            <t:ogrn>1027400012345</t:ogrn>
            <t:legalAddress>454091, г. Челябинск, ул. Кирова, д. 1</t:legalAddress>
          </t:mainInfo>
        </customer>
        <placer>
          <t:mainInfo>
            <t:fullName>ФЕДЕРАЛЬНОЕ ГОСУДАРСТВЕННОЕ БЮДЖЕТНОЕ УЧРЕЖДЕНИЕ</t:fullName>
            <t:shortName>ФГБОУ ВО ЧГМА</t:shortName>
            <t:inn>7536010483</t:inn>
            <t:kpp>753601001</t:kpp>
          </t:mainInfo>
        </placer>
        <publicationDateTime>2026-12-03T10:00:00+03:00</publicationDateTime>
        <deliveryPlaceIndication>SINGLE_PLACE</deliveryPlaceIndication>
        <placingProcedure>
          <examinationDateTime>2026-12-21T10:00:00+03:00</examinationDateTime>
          <summingupDateTime>2026-12-25T10:00:00+03:00</summingupDateTime>
        </placingProcedure>
        <submissionCloseDateTime>2026-12-20T10:00:00+03:00</submissionCloseDateTime>
        <lots>
          <t:lot>
            <t:guid>2c3d4e5f-6071-4829-8b3c-4d5e6f708192</t:guid>
            <t:ordinalNumber>1</t:ordinalNumber>
            <t:lotEditEnabled>false</t:lotEditEnabled>
            <t:lotData>
              <t:subject>Риноскоп</t:subject>
              <t:currency>
                <t:letterCode>RUB</t:letterCode>
              </t:currency>
              <t:initialSum>120000.00</t:initialSum>
              <t:lotItems>
                <t:lotItem>
                  <t:guid>3d4e5f60-7182-493a-9c4d-5e6f70819203</t:guid>
                  <t:ordinalNumber>1</t:ordinalNumber>
                  <t:okpd2>
                    <t:code>26.20.11.000</t:code>
                    <t:name>Компьютеры</t:name>
                  </t:okpd2>
                </t:lotItem>
              </t:lotItems>
            </t:lotData>
            <t:deliveryPlaceIndication>GL</t:deliveryPlaceIndication>
            <t:cancelled>false</t:cancelled>
          </t:lot>
        </lots>
      </purchaseNoticeData>
    </item>
  </body>
</purchaseNotice>
"""

CONTRACT_44 = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<ns3:export xmlns="http://zakupki.gov.ru/oos/types/1"
              xmlns:ns3="http://zakupki.gov.ru/oos/export/1"
              xmlns:ns5="http://zakupki.gov.ru/oos/EPtypes/1">
  <ns3:contract>
    <ns5:id>113288239</ns5:id>
    <ns5:publishDate>2026-02-01T10:00:00+03:00</ns5:publishDate>
    <ns5:signDate>2026-01-20</ns5:signDate>
    <ns5:regNum>2772392880526000038</ns5:regNum>
    <ns5:number>178-26-44</ns5:number>
    <ns5:contractSubject>Поставка расходных материалов</ns5:contractSubject>
    <ns5:customer>
      <ns5:shortName>МИНЗАКАЗ ВО</ns5:shortName>
      <ns5:fullName>МИНИСТЕРСТВО ЗАКУПОК ВОРОНЕЖСКОЙ ОБЛАСТИ</ns5:fullName>
      <ns5:inn>3666159455</ns5:inn>
      <ns5:kpp>366601001</ns5:kpp>
    </ns5:customer>
    <ns5:priceInfo><ns5:price>58540.00</ns5:price></ns5:priceInfo>
    <ns5:suppliersInfo>
      <ns5:supplierInfo>
        <ns5:shortName>ООО Ромашка</ns5:shortName>
        <ns5:inn>7701234567</ns5:inn>
      </ns5:supplierInfo>
    </ns5:suppliersInfo>
    <ns5:products>
      <ns5:product>
        <ns5:KTRU><ns5:OKPD2><ns5:code>26.20.11.000</ns5:code></ns5:OKPD2></ns5:KTRU>
      </ns5:product>
    </ns5:products>
  </ns3:contract>
</ns3:export>
"""


CONTRACT_223 = """<?xml version="1.0" encoding="UTF-8"?>
<contract xmlns="http://zakupki.gov.ru/223fz/contract/1"
          xmlns:t="http://zakupki.gov.ru/223fz/types/1">
  <t:header>
    <t:guid>4e5f6071-8293-4a3b-8c4d-5e6f70819203</t:guid>
    <t:createDateTime>2026-02-10T09:00:00+03:00</t:createDateTime>
  </t:header>
  <body>
    <item>
      <t:guid>5f607182-93a4-4b3c-9d5e-6f7081920304</t:guid>
      <contractData>
        <guid>60718293-a4b5-4c3d-8e5f-708192030405</guid>
        <registrationNumber>32616708029-1</registrationNumber>
        <createDateTime>2026-02-10T09:00:00+03:00</createDateTime>
        <customer>
          <t:mainInfo>
            <t:shortName>ФГБОУ ВО ЧГМА</t:shortName>
            <t:inn>7536010483</t:inn>
            <t:kpp>753601001</t:kpp>
          </t:mainInfo>
        </customer>
        <publicationDate>2026-02-11T10:00:00+03:00</publicationDate>
        <name>Поставка медицинского оборудования</name>
        <contractDate>2026-02-09</contractDate>
        <subjectContract>Поставка медицинского оборудования (риноскоп)</subjectContract>
        <price>120000.00</price>
        <currency>
          <letterCode>RUB</letterCode>
        </currency>
        <supplierInfo>
          <name>ООО Медицинские решения</name>
          <shortName>ООО Медрешения</shortName>
          <inn>7701234567</inn>
          <kpp>770701001</kpp>
        </supplierInfo>
        <urlEIS>https://zakupki.gov.ru/epz/order/notice/notice223/view/common-info.html?purchaseNumber=32616708029</urlEIS>
      </contractData>
    </item>
  </body>
</contract>
"""


NOTICE_EF2020 = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<ns3:export xmlns="http://zakupki.gov.ru/oos/types/1"
              xmlns:ns2="http://zakupki.gov.ru/oos/base/1"
              xmlns:ns3="http://zakupki.gov.ru/oos/export/1"
              xmlns:ns5="http://zakupki.gov.ru/oos/EPtypes/1">
  <ns3:epNotificationEF2020 schemeVersion="16.3">
    <ns5:id>44680644</ns5:id>
    <ns5:versionNumber>1</ns5:versionNumber>
    <ns5:commonInfo>
      <ns5:purchaseNumber>0373500003226000114</ns5:purchaseNumber>
      <ns5:docNumber>№0373500003226000114</ns5:docNumber>
      <ns5:publishDTInEIS>2026-11-21T10:21:32.480+03:00</ns5:publishDTInEIS>
      <ns5:href>https://zakupki.gov.ru/epz/order/notice/ea20/view/common-info.html?regNumber=0373500003226000114</ns5:href>
      <ns5:placingWay><ns5:code>EAP20</ns5:code><ns5:name>Электронный аукцион</ns5:name></ns5:placingWay>
      <ns5:ETP><ns5:code>ETP_EETP</ns5:code><ns5:name>РОСЭЛТОРГ (АО«ЕЭТП»)</ns5:name></ns5:ETP>
      <ns5:purchaseObjectInfo>Оказание услуг сотовой (подвижной) связи</ns5:purchaseObjectInfo>
    </ns5:commonInfo>
    <ns5:purchaseResponsibleInfo>
      <ns5:responsibleOrgInfo>
        <ns5:fullName>ГОСУДАРСТВЕННОЕ БЮДЖЕТНОЕ УЧРЕЖДЕНИЕ ГОРОДА МОСКВЫ</ns5:fullName>
        <ns5:shortName>ГБУ "СППМ"</ns5:shortName>
        <ns5:factAddress>127576, МОСКВА, УЛ. НОВГОРОДСКАЯ, Д. 14А</ns5:factAddress>
        <ns5:INN>9715414944</ns5:INN>
        <ns5:KPP>771501001</ns5:KPP>
      </ns5:responsibleOrgInfo>
      <ns5:responsibleRole>CU</ns5:responsibleRole>
      <ns5:responsibleInfo>
        <ns5:contactEMail>sppm@mos.ru</ns5:contactEMail>
        <ns5:contactPhone>7-499-9086577</ns5:contactPhone>
      </ns5:responsibleInfo>
    </ns5:purchaseResponsibleInfo>
    <ns5:notificationInfo>
      <ns5:contractConditionsInfo>
        <ns5:maxPriceInfo><ns5:maxPrice>861198.12</ns5:maxPrice></ns5:maxPriceInfo>
      </ns5:contractConditionsInfo>
      <ns5:procedureInfo>
        <ns5:collectingInfo>
          <ns5:startDT>2026-11-23T09:00:00+03:00</ns5:startDT>
          <ns5:endDT>2026-11-30T09:00:00+03:00</ns5:endDT>
        </ns5:collectingInfo>
      </ns5:procedureInfo>
      <ns5:purchaseObjectsInfo>
        <ns5:notDrugPurchaseObjectsInfo>
          <ns5:purchaseObject>
            <ns5:KTRU>
              <ns5:OKPD2><ns5:code>26.20.11.000</ns5:code></ns5:OKPD2>
            </ns5:KTRU>
          </ns5:purchaseObject>
        </ns5:notDrugPurchaseObjectsInfo>
      </ns5:purchaseObjectsInfo>
    </ns5:notificationInfo>
    <ns5:attachmentsInfo>
      <ns5:attachmentInfo>
        <ns5:fileName>Расчет НМЦК.pdf</ns5:fileName>
        <ns5:fileSize>21022</ns5:fileSize>
        <ns5:url>https://zakupki.gov.ru/44fz/filestore/public/1.0/download/pr</ns5:url>
      </ns5:attachmentInfo>
    </ns5:attachmentsInfo>
  </ns3:epNotificationEF2020>
</ns3:export>
"""


def _cfg(**env: str) -> AppConfig:
    base = {
        "MCP_ZAKUPKI_EIS_TOKEN": "token-1",
        "MCP_ZAKUPKI_EIS_SENDER": SENDER,
        "MCP_ZAKUPKI_EIS_CHANNEL": "system",
    }
    base.update(env)
    return AppConfig.from_env(base)


def _token_cfg(**env: str) -> AppConfig:
    """Конфигурация канала токена (getDocsIP, доступ по текстовому токену)."""
    base = {
        "MCP_ZAKUPKI_EIS_TOKEN": "token-1",
        "MCP_ZAKUPKI_EIS_CHANNEL": "token",
    }
    base.update(env)
    return AppConfig.from_env(base)


class _FakeSoap:
    """Заглушка SOAP-клиента: отдаёт заранее заданные ответы."""

    def __init__(self, responses: list | None = None, *, uses_token: bool = False) -> None:
        self.responses = list(responses or [])
        self.calls: list[tuple[str, dict]] = []
        self.closed = False
        self.uses_token = uses_token
        self.channel = "token" if uses_token else "system"

    async def call(self, operation: str, request: dict):
        self.calls.append((operation, request))
        if not self.responses:
            return {"dataInfo": {"archiveInfo": []}}
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def archive_headers(self) -> dict[str, str]:
        return {}

    def close(self) -> None:
        self.closed = True


class TestVersions:
    def test_schema_versions_are_declared(self) -> None:
        assert versions.FZ44_SCHEMA_VERSION == "17.0"
        assert versions.FZ44_SCHEMA_ITERATION == 2
        assert versions.FZ223_SCHEMA_VERSION == "16.3"
        assert "17.0" in versions.SCHEMA_VERSION_LABEL

    def test_manifest_lists_vendored_schemas(self) -> None:
        manifest = versions.load_manifest()
        files = manifest["files"]
        assert "fz44/BaseTypes.xsd" in files
        assert "fz223/purchase.xsd" in files
        assert files["fz44/BaseTypes.xsd"]["sha256"]
        assert manifest["fz44"]["iteration"] == 2
        assert manifest["fz223"]["version"] == "16.3"

    def test_vendored_file_matches_manifest(self) -> None:
        import hashlib

        rel = "fz223/purchase.xsd"
        path = versions.vendored_path(rel)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        assert digest == versions.manifest_digest(rel)


class TestRequestBuilders:
    def test_index_card(self) -> None:
        index = req.build_index(SENDER)
        assert index["sender"] == SENDER
        assert index["mode"] == req.MODE_PROD
        assert len(index["id"]) == 36

    def test_period_variants(self) -> None:
        assert req.build_period(exact_date="2026-11-03+03:00") == {
            "exactDate": "2026-11-03+03:00"
        }
        month = req.build_period(year=2026, month=11)
        assert month["monthInfo"]["monthNumber"] == 11
        assert month["monthInfo"]["offsetTimeZone"] == "+3"
        year = req.build_period(year=2026)
        assert year["yearInfo"]["yearNumber"][0] == 2026

    def test_selection_blocks_are_exclusive(self) -> None:
        with pytest.raises(ValueError):
            req.build_get_docs_particular(
                SENDER,
                fz_type=req.FZ_TYPE_44,
                period=req.build_period(year=2026),
                customer_inn="7707083893",
                supplier_inn="7707083893",
            )

    def test_selection_requires_a_filter(self) -> None:
        with pytest.raises(ValueError):
            req.build_get_docs_particular(
                SENDER,
                fz_type=req.FZ_TYPE_44,
                period=req.build_period(year=2026),
            )


class TestSchemaValidation:
    """Запросы должны совпадать с официальной XSD ЕИС."""

    def test_get_docs_particular_by_customer(self) -> None:
        request = req.build_get_docs_particular(
            SENDER,
            fz_type=req.FZ_TYPE_44,
            period=req.build_period(year=2026, month=11),
            customer_inn="7707083893",
        )
        xml = req_validate("getDocsParticular", request)
        assert b"7707083893" in xml
        assert b"44fz" in xml

    def test_get_docs_particular_by_supplier(self) -> None:
        request = req.build_get_docs_particular(
            SENDER,
            fz_type=req.FZ_TYPE_44,
            period=req.build_period(year=2026, month=11),
            supplier_inn="7707083893",
            supplier_kpp="770701001",
        )
        assert b"770701001" in req_validate("getDocsParticular", request)

    def test_get_docs_particular_by_purchase_code(self) -> None:
        request = req.build_get_docs_particular(
            SENDER,
            fz_type=req.FZ_TYPE_223,
            period=req.build_period(exact_date="2026-11-03+03:00"),
            purchase_code="32616708029",
        )
        assert b"32616708029" in req_validate("getDocsParticular", request)

    def test_get_public_docs_by_reg_number_44(self) -> None:
        request = req.build_get_public_docs_by_reg_number(
            SENDER, reg_number="0321200001026005946", law="44-fz"
        )
        xml = req_validate("getPublicDocsByReestrNumber", request)
        assert b"PRIZ" in xml
        assert b"0321200001026005946" in xml

    def test_get_public_docs_by_reg_number_223(self) -> None:
        request = req.build_get_public_docs_by_reg_number(
            SENDER, reg_number="32616708029", law="223-fz"
        )
        xml = req_validate("getPublicDocsByReestrNumber", request)
        assert b"RI223" in xml

    def test_get_analytical_reports(self) -> None:
        request = req.build_get_analytical_reports(
            SENDER,
            analytical_report="supplierAnalytics",
            period=req.build_period(year=2026, month=11),
        )
        assert b"supplierAnalytics" in req_validate("getAnalyticalReports", request)

    def test_get_nsi(self) -> None:
        request = req.build_get_nsi(SENDER, nsi_code="nsiAllList")
        assert b"nsiAllList" in req_validate("getNsi", request)


class TestMapping:
    def test_notice_44(self) -> None:
        kind, tender = mapping.parse_document(NOTICE_44)
        assert kind == "notice44"
        assert tender.reg_number == "0321200001026005946"
        assert tender.law_type == LawType.FZ_44
        assert tender.title == "Поставка расходных материалов"
        assert tender.customer.inn == "3666159455"
        assert tender.customer.short_name == "МИНЗАКАЗ ВО"
        assert str(tender.price_initial_rub) == "58540.00"
        assert tender.publish_date is not None
        assert tender.applications_deadline is not None
        assert tender.okpd2_codes == ["26.20.11.000"]
        assert tender.ktru_codes == ["26.20.11.000-1"]

    def test_notice_223(self) -> None:
        kind, tender = mapping.parse_document(NOTICE_223)
        assert kind == "notice223"
        assert tender.reg_number == "32616708029"
        assert tender.law_type == LawType.FZ_223
        assert tender.customer.inn == "7536010483"
        assert tender.customer.short_name == "ФГБОУ ВО ЧГМА"
        assert tender.publish_date is not None
        assert tender.applications_deadline is not None
        assert tender.auction_date is not None
        assert tender.okpd2_codes == ["26.20.11.000"]
        assert str(tender.price_initial_rub) == "120000.00"

    def test_contract_44(self) -> None:
        kind, facts = mapping.parse_document(CONTRACT_44)
        assert kind == "contract44"
        assert facts.customer_inn == "3666159455"
        assert facts.customer_name == "МИНЗАКАЗ ВО"
        assert facts.supplier_inn == "7701234567"
        assert facts.supplier_name == "ООО Ромашка"
        assert facts.subject == "Поставка расходных материалов"
        assert str(facts.price) == "58540.00"
        assert facts.reg_number == "2772392880526000038"
        assert facts.contract_number == "178-26-44"
        assert facts.sign_date is not None
        assert facts.okpd2_codes == ["26.20.11.000"]

    def test_contract_223(self) -> None:
        kind, facts = mapping.parse_document(CONTRACT_223)
        assert kind == "contract223"
        assert facts.law_type == LawType.FZ_223
        assert facts.reg_number == "32616708029-1"
        assert facts.customer_inn == "7536010483"
        assert facts.customer_name == "ФГБОУ ВО ЧГМА"
        assert facts.supplier_inn == "7701234567"
        assert facts.supplier_name == "ООО Медрешения"
        assert facts.subject == "Поставка медицинского оборудования (риноскоп)"
        assert str(facts.price) == "120000.00"
        assert facts.sign_date is not None

    def test_unknown_document_is_ignored(self) -> None:
        kind, parsed = mapping.parse_document("<foo><bar/></foo>")
        assert kind is None
        assert parsed is None


class Test223Schema:
    """Фикстура извещения 223-ФЗ должна соответствовать схеме `purchase.xsd`."""

    def test_notice_validates_against_purchase_xsd(self) -> None:
        from lxml import etree

        path = str(versions.vendored_path("fz223/purchase.xsd"))
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        schema = etree.XMLSchema(etree.parse(path, parser))
        doc = etree.fromstring(NOTICE_223.encode("utf-8"), parser)
        assert schema.validate(doc), "; ".join(str(e) for e in schema.error_log)


class TestArchives:
    def test_extract_xml_members(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("contract.xml", CONTRACT_44)
            archive.writestr("readme.txt", "не xml")
        files = archives.extract_xml_members(buffer.getvalue())
        assert list(files) == ["contract.xml"]
        assert b"contract" in files["contract.xml"]

    def test_broken_archive(self) -> None:
        from mcp_zakupki.errors import ParseError

        with pytest.raises(ParseError):
            archives.extract_xml_members(b"not a zip")

    async def test_archive_404_is_retried(self, monkeypatch) -> None:
        """ЕИС отдаёт ссылку до сборки архива — 404 значит «ещё не готово»."""
        calls = {"n": 0}

        class _Response:
            status_code = 404
            content = b""

        class _Client:
            async def get(self, url):
                calls["n"] += 1
                if calls["n"] < archives.ARCHIVE_RETRIES:
                    return _Response()
                return type(
                    "_Ok",
                    (),
                    {"status_code": 200, "content": _zip_of({"a.xml": "<x/>"})},
                )()

            async def aclose(self) -> None:
                return None

        monkeypatch.setattr(archives, "ARCHIVE_RETRY_DELAY", 0)
        payload = await archives.download_archive(
            _cfg(), "https://eis/dstore/a.zip", client=_Client()
        )
        assert calls["n"] == archives.ARCHIVE_RETRIES
        assert payload

    async def test_archive_404_gives_not_found(self, monkeypatch) -> None:
        """Если архив так и не отдался — честный not_found с понятным текстом."""
        from mcp_zakupki.errors import NotFoundError

        class _Response:
            status_code = 404
            content = b""

        class _Client:
            async def get(self, url):
                return _Response()

            async def aclose(self) -> None:
                return None

        monkeypatch.setattr(archives, "ARCHIVE_RETRY_DELAY", 0)
        with pytest.raises(NotFoundError):
            await archives.download_archive(
                _cfg(), "https://eis/dstore/a.zip", client=_Client()
            )

    async def test_unavailable_archive_does_not_abort_search(
        self, monkeypatch
    ) -> None:
        """Один недоступный архив не должен обрывать поиск целиком."""
        payload = _zip_of({"contract_1.xml": CONTRACT_44})
        soap = _FakeSoap(
            [
                {
                    "dataInfo": {
                        "archiveUrl": [
                            "https://eis/dstore/broken.zip",
                            "https://eis/dstore/good.zip",
                        ]
                    }
                }
            ],
            uses_token=True,
        )
        provider = EisOfficialProvider(_token_cfg(), client=soap)

        async def _download(config, url, *, headers=None, client=None):
            if url.endswith("broken.zip"):
                raise NotFoundError("архив не отдался")
            return payload

        monkeypatch.setattr(
            "mcp_zakupki.providers.eis_official.archives.download_archive",
            _download,
        )
        cards = await provider.search_documents(
            DocumentSearchFilter(subsystem="RGK", reg_number="2772392880526000038")
        )
        assert len(cards) == 1
        assert cards[0].reg_number == "2772392880526000038"


class TestProvider:
    async def test_requires_credentials(self) -> None:
        provider = EisOfficialProvider(_cfg(MCP_ZAKUPKI_EIS_TOKEN=""))
        assert not provider.is_configured

    async def test_info_declares_capabilities(self) -> None:
        provider = EisOfficialProvider(_cfg())
        info = provider.info
        assert info.name == "eis_official"
        assert info.requires_auth
        assert "17.0" in info.label

    async def test_search_rejects_free_text(self) -> None:
        soap = _FakeSoap()
        provider = EisOfficialProvider(_cfg(), client=soap)
        with pytest.raises(ValidationError):
            await provider.search_tenders(TenderSearchFilter(query="бумага"))

    async def test_search_rejects_regions(self) -> None:
        soap = _FakeSoap()
        provider = EisOfficialProvider(_cfg(), client=soap)
        with pytest.raises(ValidationError):
            await provider.search_tenders(
                TenderSearchFilter(customer_inn="7707083893", regions=["66"])
            )

    async def test_search_without_inn_is_rejected(self) -> None:
        soap = _FakeSoap()
        provider = EisOfficialProvider(_cfg(), client=soap)
        with pytest.raises(ValidationError):
            await provider.search_tenders(TenderSearchFilter())

    async def test_get_tender_44_reads_archive(self, monkeypatch) -> None:
        payload = _zip_of({"epNotificationEZK2020.xml": NOTICE_44})
        soap = _FakeSoap(
            [{"dataInfo": {"archiveInfo": [{"archiveUrl": "https://eis/arch.zip"}]}}]
        )
        provider = EisOfficialProvider(_cfg(), client=soap)
        monkeypatch.setattr(
            "mcp_zakupki.providers.eis_official.archives.download_archive",
            _async_return(payload),
        )
        tender = await provider.get_tender("0321200001026005946")
        assert tender.reg_number == "0321200001026005946"
        assert tender.source_provider == "eis_official"
        assert soap.calls[0][0] == "getPublicDocsByReestrNumber"

    async def test_get_tender_not_found(self) -> None:
        soap = _FakeSoap([{"dataInfo": {"noData": True}}])
        provider = EisOfficialProvider(_cfg(), client=soap)
        with pytest.raises(NotFoundError):
            await provider.get_tender("0321200001026005946")

    async def test_get_tender_rejects_bad_number(self) -> None:
        provider = EisOfficialProvider(_cfg(), client=_FakeSoap())
        with pytest.raises(ValidationError):
            await provider.get_tender("123")

    async def test_customer_history_aggregates_contracts(self, monkeypatch) -> None:
        payload = _zip_of({"contract.xml": CONTRACT_44})
        soap = _FakeSoap(
            [{"dataInfo": {"archiveInfo": [{"archiveUrl": "https://eis/arch.zip"}]}}]
        )
        provider = EisOfficialProvider(_cfg(), client=soap)
        monkeypatch.setattr(
            "mcp_zakupki.providers.eis_official.archives.download_archive",
            _async_return(payload),
        )
        summary = await provider.get_customer_history(
            inn="3666159455", period_from="2026-01-01", period_to="2026-12-31"
        )
        assert summary.org_inn == "3666159455"
        assert summary.org_role == "customer"
        assert summary.tenders_total == 1
        assert str(summary.total_volume_rub) == "58540.00"
        assert summary.coverage == "full"
        assert summary.source_provider == "eis_official"

    async def test_supplier_stats_aggregates_contracts(self, monkeypatch) -> None:
        payload = _zip_of({"contract.xml": CONTRACT_44})
        soap = _FakeSoap(
            [{"dataInfo": {"archiveInfo": [{"archiveUrl": "https://eis/arch.zip"}]}}]
        )
        provider = EisOfficialProvider(_cfg(), client=soap)
        monkeypatch.setattr(
            "mcp_zakupki.providers.eis_official.archives.download_archive",
            _async_return(payload),
        )
        summary = await provider.get_supplier_stats(
            inn="7701234567", period_from="2026-01-01", period_to="2026-12-31"
        )
        assert summary.org_role == "supplier"
        assert summary.tenders_total == 1
        assert summary.monthly_distribution

    async def test_error_info_becomes_provider_error(self) -> None:
        soap = _FakeSoap(
            [{"dataInfo": {"errorInfo": {"code": "13", "message": "нет прав"}}}]
        )
        provider = EisOfficialProvider(_cfg(), client=soap)
        with pytest.raises(ProviderUnavailableError):
            await provider.get_tender("0321200001026005946")

    async def test_missing_sender_is_reported(self) -> None:
        provider = EisOfficialProvider(_cfg(MCP_ZAKUPKI_EIS_SENDER=""), client=_FakeSoap())
        with pytest.raises(ProviderUnavailableError):
            await provider.get_tender("0321200001026005946")


class TestProxyMode:
    """Работа через локальный TLS-прокси (stunnel из КриптоПро CSP)."""

    def _cfg(self, proxy: str) -> AppConfig:
        return _cfg(MCP_ZAKUPKI_EIS_PROXY=proxy)
    def test_service_endpoint_keeps_path(self) -> None:
        from mcp_zakupki.providers.eis_official.soap import EisSoapClient

        client = EisSoapClient(self._cfg("http://127.0.0.1:8843"))
        assert client.uses_proxy
        assert client._service_endpoint() == (
            "http://127.0.0.1:8843/eis-integration/services-mis/getDocsMis"
        )

    def test_direct_mode_without_proxy(self) -> None:
        from mcp_zakupki.providers.eis_official.soap import EisSoapClient

        client = EisSoapClient(_cfg())
        assert not client.uses_proxy
        assert client._service_endpoint().startswith("https://int44.zakupki.gov.ru/")

    def test_archive_url_is_rewritten_to_proxy(self) -> None:
        url = "https://int44.zakupki.gov.ru/dstore/compound?docRequestUid=abc"
        rewritten = archives.rewrite_to_proxy(url, "http://127.0.0.1:8843")
        assert rewritten == "http://127.0.0.1:8843/dstore/compound?docRequestUid=abc"

    def test_archive_url_unchanged_without_proxy(self) -> None:
        url = "https://int44.zakupki.gov.ru/dstore/compound?docRequestUid=abc"
        assert archives.rewrite_to_proxy(url, None) == url

    async def test_unreachable_proxy_is_reported(self) -> None:
        from mcp_zakupki.errors import ConfigurationError
        from mcp_zakupki.providers.eis_official.soap import EisSoapClient

        # порт 1 заведомо не слушается
        client = EisSoapClient(self._cfg("http://127.0.0.1:1"))
        with pytest.raises(ConfigurationError):
            await client.call(
                "getDocsParticular",
                req.build_get_docs_particular(
                    SENDER,
                    fz_type=req.FZ_TYPE_44,
                    period=req.build_period(year=2026),
                    customer_inn="7707083893",
                ),
            )

    async def test_call_through_local_proxy(self) -> None:
        """Полный путь через локальный HTTP-эндпоинт в роли stunnel."""
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        seen: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                seen.append(self.path)
                payload = (
                    b'<?xml version="1.0" encoding="UTF-8"?>'
                    b'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
                    b"<soap:Body><getDocsParticularResponse "
                    b'xmlns="http://zakupki.gov.ru/fz44/get-docs-mis/ws">'
                    b"<index><id>x</id></index>"
                    b"<dataInfo><noData>true</noData></dataInfo>"
                    b"</getDocsParticularResponse></soap:Body></soap:Envelope>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/xml; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            from mcp_zakupki.providers.eis_official.soap import EisSoapClient

            client = EisSoapClient(self._cfg(f"http://127.0.0.1:{port}"))
            response = await client.call(
                "getDocsParticular",
                req.build_get_docs_particular(
                    SENDER,
                    fz_type=req.FZ_TYPE_44,
                    period=req.build_period(year=2026),
                    customer_inn="7707083893",
                ),
            )
            assert response is not None
            # Путь сервиса сохраняется — stunnel пересылает его как есть.
            assert seen == ["/eis-integration/services-mis/getDocsMis"]
        finally:
            server.shutdown()


class TestTokenChannel:
    """Канал токена: сервис отдачи документов для физлиц и ИП (getDocsIP)."""

    def test_channel_is_token_by_default(self) -> None:
        cfg = AppConfig.from_env({"MCP_ZAKUPKI_EIS_TOKEN": "t"})
        assert cfg.providers.eis_channel == "token"

    def test_service_endpoint_points_to_get_docs_ip(self) -> None:
        from mcp_zakupki.providers.eis_official.soap import EisSoapClient

        client = EisSoapClient(_token_cfg())
        assert client.uses_token
        assert client._service_endpoint().endswith("/services/getDocsIP")

    def test_only_token_is_needed_for_configuration(self) -> None:
        provider = EisOfficialProvider(_token_cfg())
        assert provider.is_configured

    def test_missing_token_is_reported(self) -> None:
        provider = EisOfficialProvider(_token_cfg(MCP_ZAKUPKI_EIS_TOKEN=""))
        assert not provider.is_configured

    def test_requests_validate_against_ip_schema(self) -> None:
        request = req.build_ip_get_docs_by_org_region(
            org_region="77",
            exact_date="2026-11-03",
            subsystem_type=req.SUBSYSTEM_PRIZ_44,
            document_type=req.DOCUMENT_TYPE_44,
        )
        xml = req_validate("getDocsByOrgRegion", request, channel="token")
        assert b"<orgRegion>77</orgRegion>" in xml
        assert b"epNotificationEF2020" in xml

    def test_request_by_reg_number_validates(self) -> None:
        request = req.build_ip_get_docs_by_reestr_number(
            reestr_number="32616708029", subsystem_type=req.SUBSYSTEM_RI_223
        )
        xml = req_validate("getDocsByReestrNumber", request, channel="token")
        assert b"RI223" in xml
        assert b"32616708029" in xml

    def test_index_card_has_no_sender(self) -> None:
        """В схеме getDocsIP у индексной карточки нет поля sender."""
        request = req.build_ip_get_docs_by_org_region(
            org_region="77", exact_date="2026-11-03"
        )
        assert "sender" not in request["index"]

    def test_token_goes_to_soap_header(self) -> None:
        from mcp_zakupki.providers.eis_official.soap import EisSoapClient

        client = EisSoapClient(_token_cfg())
        headers = client._soap_headers()
        assert len(headers) == 1
        assert headers[0].tag == "individualPerson_token"
        assert headers[0].text == "token-1"

    def test_token_goes_to_archive_download_header(self) -> None:
        from mcp_zakupki.providers.eis_official.soap import EisSoapClient

        client = EisSoapClient(_token_cfg())
        assert client.archive_headers() == {"individualPerson_token": "token-1"}

    async def test_search_by_region_requires_region(self) -> None:
        provider = EisOfficialProvider(_token_cfg(), client=_FakeSoap())
        with pytest.raises(ValidationError):
            await provider.search_tenders(TenderSearchFilter(query="бумага"))

    async def test_search_reads_archive_and_filters_locally(self, monkeypatch) -> None:
        payload = _zip_of({"epNotificationEF2020_1.xml": NOTICE_EF2020})
        soap = _FakeSoap(
            [{"dataInfo": {"archiveUrl": ["https://eis/dstore/a.zip"]}}],
            uses_token=True,
        )
        provider = EisOfficialProvider(_token_cfg(), client=soap)
        monkeypatch.setattr(
            "mcp_zakupki.providers.eis_official.archives.download_archive",
            _async_return(payload),
        )
        result = await provider.search_tenders(
            TenderSearchFilter(
                regions=["77"],
                publish_date_from="2026-11-21",
                publish_date_to="2026-11-21",
                law_type=[LawType.FZ_44],
            )
        )
        assert result.total_estimated == 1
        tender = result.tenders[0]
        assert tender.reg_number == "0373500003226000114"
        assert tender.title == "Оказание услуг сотовой (подвижной) связи"
        assert tender.customer.short_name == 'ГБУ "СППМ"'
        assert tender.customer.inn == "9715414944"
        assert str(tender.price_initial_rub) == "861198.12"
        assert tender.okpd2_codes == ["26.20.11.000"]
        assert tender.platform == Platform.ROSELTORG
        assert soap.calls[0][0] == "getDocsByOrgRegion"

    async def test_search_filters_by_query(self, monkeypatch) -> None:
        payload = _zip_of({"epNotificationEF2020_1.xml": NOTICE_EF2020})
        soap = _FakeSoap(
            [{"dataInfo": {"archiveUrl": ["https://eis/dstore/a.zip"]}}],
            uses_token=True,
        )
        provider = EisOfficialProvider(_token_cfg(), client=soap)
        monkeypatch.setattr(
            "mcp_zakupki.providers.eis_official.archives.download_archive",
            _async_return(payload),
        )
        result = await provider.search_tenders(
            TenderSearchFilter(
                query="бумага",
                regions=["77"],
                publish_date_from="2026-11-21",
                publish_date_to="2026-11-21",
                law_type=[LawType.FZ_44],
            )
        )
        assert result.total_estimated == 0


class TestDocumentSearch:
    """Поиск документов ЕИС в терминах подсистем."""

    async def test_by_reg_number_needs_no_region(self, monkeypatch) -> None:
        payload = _zip_of({"contract_1.xml": CONTRACT_44})
        soap = _FakeSoap(
            [{"dataInfo": {"archiveUrl": ["https://eis/dstore/a.zip"]}}],
            uses_token=True,
        )
        provider = EisOfficialProvider(_token_cfg(), client=soap)
        monkeypatch.setattr(
            "mcp_zakupki.providers.eis_official.archives.download_archive",
            _async_return(payload),
        )
        cards = await provider.search_documents(
            DocumentSearchFilter(subsystem="RGK", reg_number="2772392880526000038")
        )
        assert len(cards) == 1
        card = cards[0]
        assert card.subsystem == "RGK"
        assert card.document_type == "contract"
        assert card.reg_number == "2772392880526000038"
        assert card.customer is not None
        assert card.customer.inn == "3666159455"
        assert str(card.price_rub) == "58540.00"
        assert soap.calls[0][0] == "getDocsByReestrNumber"
        # Регион в запросе не участвует — он не нужен по реестровому номеру.
        assert "orgRegion" not in str(soap.calls[0][1])

    async def test_by_region_and_date(self, monkeypatch) -> None:
        payload = _zip_of({"epNotificationEF2020_1.xml": NOTICE_EF2020})
        soap = _FakeSoap(
            [{"dataInfo": {"archiveUrl": ["https://eis/dstore/a.zip"]}}],
            uses_token=True,
        )
        provider = EisOfficialProvider(_token_cfg(), client=soap)
        monkeypatch.setattr(
            "mcp_zakupki.providers.eis_official.archives.download_archive",
            _async_return(payload),
        )
        cards = await provider.search_documents(
            DocumentSearchFilter(
                subsystem="PRIZ",
                region="77",
                publish_date_from="2026-11-21",
                publish_date_to="2026-11-21",
            )
        )
        assert len(cards) == 1
        assert cards[0].subsystem == "PRIZ"
        assert cards[0].document_type == "epNotificationEF2020"
        assert soap.calls[0][0] == "getDocsByOrgRegion"
        assert soap.calls[0][1]["selectionParams"]["orgRegion"] == "77"

    async def test_region_is_required_without_reg_number(self) -> None:
        provider = EisOfficialProvider(_token_cfg(), client=_FakeSoap(uses_token=True))
        with pytest.raises(ValidationError):
            await provider.search_documents(DocumentSearchFilter(subsystem="RGK"))

    async def test_unknown_subsystem_rejected(self) -> None:
        provider = EisOfficialProvider(_token_cfg(), client=_FakeSoap(uses_token=True))
        with pytest.raises(ValidationError):
            await provider.search_documents(
                DocumentSearchFilter(subsystem="NOPE", reg_number="123")
            )

    async def test_system_channel_refuses_document_search(self) -> None:
        provider = EisOfficialProvider(_cfg(), client=_FakeSoap())
        with pytest.raises(ValidationError):
            await provider.search_documents(
                DocumentSearchFilter(subsystem="RGK", reg_number="2772392880526000038")
            )

    async def test_get_document_by_reg_number(self, monkeypatch) -> None:
        payload = _zip_of({"contract_1.xml": CONTRACT_44})
        soap = _FakeSoap(
            [{"dataInfo": {"archiveUrl": ["https://eis/dstore/a.zip"]}}],
            uses_token=True,
        )
        provider = EisOfficialProvider(_token_cfg(), client=soap)
        monkeypatch.setattr(
            "mcp_zakupki.providers.eis_official.archives.download_archive",
            _async_return(payload),
        )
        card = await provider.get_document(
            "2772392880526000038", subsystem="RGK"
        )
        assert card.reg_number == "2772392880526000038"
        assert card.subsystem == "RGK"

    def test_catalog_lists_operations_and_subsystems(self) -> None:
        provider = EisOfficialProvider(_token_cfg())
        catalog = provider.catalog()
        assert catalog["channel"] == "token"
        names = {op["name"] for op in catalog["operations"]}
        assert "getDocsByOrgRegion" in names
        assert "getDocsByReestrNumber" in names
        assert "getNsi" in names
        codes = {sub["code"] for sub in catalog["subsystems"]}
        assert codes == {"PRIZ", "RI223", "RGK", "RD223"}
        rgk = next(s for s in catalog["subsystems"] if s["code"] == "RGK")
        assert "contract" in rgk["document_types"]

    def test_ea_docs_request_validates(self) -> None:
        request = req.build_ip_get_ea_docs(
            spz_code="03732006493", exact_date="2026-11-03"
        )
        xml = req_validate("getEADocs", request, channel="token")
        assert b"03732006493" in xml

    def test_nsi_reference_code_is_exclusive(self) -> None:
        with pytest.raises(ValueError):
            req.build_ip_get_nsi(nsi_code="nsiAllList", nsi_code_223="nsiAllList")
        with pytest.raises(ValueError):
            req.build_ip_get_nsi()
        request = req.build_ip_get_nsi(nsi_code_223="nsiCustomerRegistry")
        assert request["selectionParams"]["nsiCode223"] == "nsiCustomerRegistry"
        assert "nsiCode44" not in request["selectionParams"]


# --- helpers ---------------------------------------------------------------


def req_validate(operation: str, request: dict, *, channel: str = "system") -> bytes:
    """Проверить запрос по официальной XSD ЕИС."""
    from mcp_zakupki.providers.eis_official.validation import validate_request

    return validate_request(operation, request, channel=channel)


def _zip_of(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _async_return(value):
    async def _inner(*args, **kwargs):
        return value

    return _inner
