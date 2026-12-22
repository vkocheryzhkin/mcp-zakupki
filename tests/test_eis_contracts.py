"""Поиск документов ЕИС: реестры контрактов (РГК) и договоров (РД223)."""

from __future__ import annotations

import pytest
import respx

from mcp_zakupki.context import ServiceContext
from mcp_zakupki.errors import ValidationError
from mcp_zakupki.providers.eis_public import parse_contracts_html
from mcp_zakupki.schemas import LawType
from mcp_zakupki.tools.search_documents import search_documents

CONTRACT_44_CARD = """
<div class="row no-gutters registry-entry__form mr-0">
  <div class="col-8 pr-0 mr-21px">
    <div class="registry-entry__header">
      <div class="d-flex registry-entry__header-mid align-items-center mt-4">
        <div class="registry-entry__header-mid__number">
          <a target="_blank" href="/epz/contract/contractCard/common-info.html?reestrNumber=3621000294323000003">
            № 3621000294323000003
          </a>
        </div>
        <div class="registry-entry__header-mid__title"> Исполнение завершено </div>
      </div>
    </div>
    <div class="registry-entry__body">
      <div class="registry-entry__body-block">
        <div class="registry-entry__body-title">Заказчик</div>
        <div class="registry-entry__body-href">
          <a href="/epz/organization/view/info.html?inn=6210002943&amp;kpp=621001001">
            УПРАВЛЕНИЕ СТРОИТЕЛЬНОГО КОМПЛЕКСА
          </a>
        </div>
      </div>
      <div class="registry-entry__body-block">
        <div class="registry-entry__body-title">Контракт</div>
        <div class="registry-entry__body-value"> № 08592000011230062670001 </div>
      </div>
      <div class="lots-wrap-content__body--item">
        <div class="d-flex lots-wrap-content__body__title">Объекты закупки</div>
        <div class="d-flex lots-wrap-content__body__val">
          <span class="pl-0 col"><span>Приобретение жилого помещения</span></span>
        </div>
      </div>
    </div>
  </div>
  <div class="col d-flex flex-column registry-entry__right-block b-left">
    <div class="price-block">
      <div class="price-block__title">Цена контракта</div>
      <div class="price-block__value"> 1 360 605,18&nbsp;₽ </div>
    </div>
    <div class="data-block mt-auto">
      <div class="data-block__title">Заключение контракта</div>
      <div class="data-block__value">20.06.2023</div>
      <div class="data-block__title">Срок исполнения</div>
      <div class="data-block__value">01.07.2023 — 31.12.2023</div>
    </div>
  </div>
</div>
"""

CONTRACT_223_CARD = """
<div class="row no-gutters registry-entry__form mr-0">
  <div class="col-8 pr-0 mr-21px">
    <div class="registry-entry__header">
      <div class="d-flex registry-entry__header-mid align-items-center mt-3">
        <div class="registry-entry__header-mid__number">
          <a target="_blank" href="/epz/contractfz223/card/contract-info.html?reestrNumber=57707083893220007900000">
            № <span>57707083893220007900000</span>
          </a>
        </div>
        <div class="registry-entry__header-mid__title"> Исполнение завершено </div>
      </div>
    </div>
    <div class="registry-entry__body">
      <div class="registry-entry__body-block">
        <div class="registry-entry__body-title">Номер договора</div>
        <div class="registry-entry__body-value"> 50003912437 </div>
      </div>
      <div class="registry-entry__body-block">
        <div class="registry-entry__body-title">Заказчик</div>
        <div class="registry-entry__body-href">
          <a href="https://zakupki.gov.ru/epz/organization/view223/info.html?inn=7707083893&amp;kpp=773601001">
            ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО "СБЕРБАНК РОССИИ"
          </a>
        </div>
      </div>
    </div>
  </div>
  <div class="col d-flex flex-column registry-entry__right-block b-left">
    <div class="price-block">
      <div class="price-block__title">Цена договора</div>
      <div class="price-block__value"> 407 605 901,95 ₽ </div>
    </div>
    <div class="data-block mt-auto">
      <div class="data-block__title">Заключение договора</div>
      <div class="data-block__value">30.12.2021</div>
      <div class="data-block__title">Срок исполнения</div>
      <div class="data-block__value"> 01.11.2021 — 31.01.2022 </div>
    </div>
  </div>
</div>
"""


#: Значение `customerIdOrg` из карточки организации (отбор по заказчику).
CUSTOMER_ID_ORG = (
    '-1:ТЕСТОВАЯ ОРГАНИЗАЦИЯzZ03732006493zZ03732006493zZzZ7707083893'
    'zZzZ773601001zZ1027707083893'
)

#: Карточка организации: ссылка на реестр контрактов 44-ФЗ с отбором
#: по заказчику.
ORG_CARD_44 = f"""
<div class="registry-entry__form">
  <a href="/epz/contract/search/results.html?morphology=on&amp;fz44=on
    &amp;customerIdOrg={CUSTOMER_ID_ORG.replace(' ', '%20')}">
    Контракты
  </a>
</div>
"""


class TestParseContracts:
    def test_contract_44_card(self) -> None:
        cards = parse_contracts_html(CONTRACT_44_CARD, law_type=LawType.FZ_44)
        assert len(cards) == 1
        card = cards[0]
        assert card.reg_number == "3621000294323000003"
        assert card.law_type == LawType.FZ_44
        assert card.contract_number == "08592000011230062670001"
        assert card.subject == "Приобретение жилого помещения"
        assert card.customer.inn == "6210002943"
        assert card.customer.short_name == "УПРАВЛЕНИЕ СТРОИТЕЛЬНОГО КОМПЛЕКСА"
        assert str(card.price_rub) == "1360605.18"
        assert card.status == "Исполнение завершено"
        assert card.signed_date is not None
        assert card.execution_period == "01.07.2023 — 31.12.2023"
        assert card.url_eis.endswith("reestrNumber=3621000294323000003")

    def test_contract_223_card(self) -> None:
        cards = parse_contracts_html(CONTRACT_223_CARD, law_type=LawType.FZ_223)
        assert len(cards) == 1
        card = cards[0]
        assert card.reg_number == "57707083893220007900000"
        assert card.law_type == LawType.FZ_223
        assert card.contract_number == "50003912437"
        assert card.customer.inn == "7707083893"
        assert str(card.price_rub) == "407605901.95"
        assert card.signed_date is not None

    def test_empty_page(self) -> None:
        assert parse_contracts_html("<html><body>Пусто</body></html>") == []


@pytest.mark.asyncio
class TestSearchDocuments:
    async def test_searches_both_registries(self, app_config) -> None:
        with respx.mock as router:
            route44 = router.get(
                "https://zakupki.gov.ru/epz/contract/search/results.html"
            ).respond(200, text=CONTRACT_44_CARD)
            route223 = router.get(
                "https://zakupki.gov.ru/epz/contractfz223/search/results.html"
            ).respond(200, text=CONTRACT_223_CARD)
            # Реестр 44-ФЗ отбирает заказчика параметром customerIdOrg —
            # ссылкой из карточки организации.
            router.get(
                "https://zakupki.gov.ru/epz/organization/search/results.html"
            ).respond(200, text=ORG_CARD_44)
            async with ServiceContext(app_config) as ctx:
                cards = await search_documents(ctx, customer_inn="7707083893")
        assert [c.subsystem for c in cards] == ["RGK", "RD223"]
        assert [c.law_type for c in cards] == [LawType.FZ_44, LawType.FZ_223]
        assert route44.call_count == 1
        assert route223.call_count == 1

    async def test_customer_filter_uses_customer_id_org(self, app_config) -> None:
        with respx.mock as router:
            route44 = router.get(
                "https://zakupki.gov.ru/epz/contract/search/results.html",
                params={"customerIdOrg": CUSTOMER_ID_ORG},
            ).respond(200, text=CONTRACT_44_CARD)
            router.get(
                "https://zakupki.gov.ru/epz/organization/search/results.html"
            ).respond(200, text=ORG_CARD_44)
            async with ServiceContext(app_config) as ctx:
                cards = await search_documents(
                    ctx, customer_inn="7707083893", subsystem="RGK"
                )
        assert len(cards) == 1
        assert route44.call_count == 1

    async def test_single_subsystem(self, app_config) -> None:
        with respx.mock as router:
            router.get(
                "https://zakupki.gov.ru/epz/contractfz223/search/results.html"
            ).respond(200, text=CONTRACT_223_CARD)
            async with ServiceContext(app_config) as ctx:
                cards = await search_documents(
                    ctx, customer_inn="7707083893", subsystem="RD223"
                )
        assert len(cards) == 1
        assert cards[0].subsystem == "RD223"

    async def test_requires_filter(self, app_config) -> None:
        async with ServiceContext(app_config) as ctx:
            with pytest.raises(ValidationError):
                await search_documents(ctx)

    async def test_rejects_unknown_subsystem(self, app_config) -> None:
        async with ServiceContext(app_config) as ctx:
            with pytest.raises(ValidationError):
                await search_documents(ctx, query="бумага", subsystem="NOPE")

    async def test_rejects_unsupported_law(self, app_config) -> None:
        async with ServiceContext(app_config) as ctx:
            with pytest.raises(ValidationError):
                await search_documents(ctx, query="бумага", law_type=["615-pp"])

    async def test_invalid_inn_rejected(self, app_config) -> None:
        async with ServiceContext(app_config) as ctx:
            with pytest.raises(ValidationError):
                await search_documents(ctx, customer_inn="bad")
