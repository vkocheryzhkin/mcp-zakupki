"""Proof-of-work защита Anubis на zakupki.gov.ru: разбор задания и решение PoW."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest
import respx
from httpx import Response

from mcp_zakupki.config import AppConfig
from mcp_zakupki.providers import anubis
from mcp_zakupki.providers.http_client import HttpAdapter

CHALLENGE_HTML = """<!doctype html><html lang="ru"><head>
<script id="anubis_version" type="application/json">"v1.27.1"</script>
<script id="anubis_challenge" type="application/json">%s</script>
<script id="anubis_base_prefix" type="application/json">""</script>
</head><body><p id="status">считаем...</p></body></html>"""

CHALLENGE_PAYLOAD = {
    "rules": {"algorithm": "fast", "difficulty": 2},
    "challenge": {
        "id": "01a278e4-730b-7157-9761-5562ccfabe3e",
        "randomData": "6af8b1d3f3f99d7edaabea389672cdc33c4316a9c181846bd47d570231f79af74c5dcea027298e5ec51687594df46bf06fee682f7ffe07b1adf6c4a6451e602f",
        "spent": False,
    },
}


def _challenge_html() -> str:
    return CHALLENGE_HTML % json.dumps(CHALLENGE_PAYLOAD)


class TestParseChallenge:
    def test_parses_challenge(self) -> None:
        challenge = anubis.parse_challenge(_challenge_html())
        assert challenge is not None
        assert challenge.id == "01a278e4-730b-7157-9761-5562ccfabe3e"
        assert challenge.difficulty == 2
        assert challenge.algorithm == "fast"
        assert challenge.random_data == CHALLENGE_PAYLOAD["challenge"]["randomData"]
        assert challenge.base_prefix == ""

    def test_plain_page_is_not_a_challenge(self) -> None:
        assert anubis.parse_challenge("<html><body>реестр</body></html>") is None

    def test_broken_json_is_not_a_challenge(self) -> None:
        html = '<script id="anubis_challenge" type="application/json">{oops</script>'
        assert anubis.parse_challenge(html) is None


class TestProofOfWork:
    def test_finds_nonce_with_required_leading_zeros(self) -> None:
        data = "abc123"
        hash_hex, nonce = anubis.solve_proof_of_work(data, 3)
        digest = hashlib.sha256(f"{data}{nonce}".encode()).hexdigest()
        assert digest == hash_hex
        assert digest.startswith("000")

    def test_rejects_zero_difficulty(self) -> None:
        with pytest.raises(ValueError):
            anubis.solve_proof_of_work("abc", 0)

    def test_gives_up_after_max_nonce(self) -> None:
        with pytest.raises(RuntimeError):
            anubis.solve_proof_of_work("abc", 64, max_nonce=10)


class TestLooksLikeChallenge:
    def test_detects_html_challenge(self) -> None:
        response = Response(200, text=_challenge_html(),
                            headers={"content-type": "text/html; charset=utf-8"})
        assert anubis.looks_like_challenge(response)

    def test_ignores_json(self) -> None:
        response = Response(200, json={"ok": True})
        assert not anubis.looks_like_challenge(response)

    def test_ignores_normal_html(self) -> None:
        response = Response(200, text="<html>реестр извещений</html>",
                            headers={"content-type": "text/html"})
        assert not anubis.looks_like_challenge(response)


class TestAdapterIntegration:
    async def test_solves_challenge_and_retries(self, tmp_path) -> None:
        cfg = AppConfig.from_env({"MCP_ZAKUPKI_CACHE_DB": str(tmp_path / "c.sqlite")})
        adapter = HttpAdapter(cfg)
        seen: list[str] = []

        def _real_page(request: httpx.Request) -> Response:
            seen.append(str(request.url))
            return Response(200, text="<html>данные</html>",
                            headers={"content-type": "text/html"})

        with respx.mock:
            respx.get("https://zakupki.gov.ru/epz/order/extendedsearch/results.html").mock(
                side_effect=[Response(200, text=_challenge_html(),
                                     headers={"content-type": "text/html"}),
                             _real_page]
            )
            respx.get(
                "https://zakupki.gov.ru/.within.website/x/cmd/anubis/api/pass-challenge"
            ).mock(side_effect=lambda request: _pass_challenge(request))
            body = await adapter.get_text(
                "https://zakupki.gov.ru/epz/order/extendedsearch/results.html",
                provider_name="test",
            )
        assert "данные" in body
        # первый запрос отдал задание, второй (после PoW) — данные
        assert len(seen) == 1

    async def test_disabled_by_config(self, tmp_path) -> None:
        cfg = AppConfig.from_env({
            "MCP_ZAKUPKI_CACHE_DB": str(tmp_path / "c.sqlite"),
            "MCP_ZAKUPKI_SOLVE_ANUBIS": "0",
        })
        adapter = HttpAdapter(cfg)
        with respx.mock:
            respx.get("https://zakupki.gov.ru/epz/order/extendedsearch/results.html").mock(
                side_effect=lambda request: Response(200, text=_challenge_html(),
                                                     headers={"content-type": "text/html"})
            )
            body = await adapter.get_text(
                "https://zakupki.gov.ru/epz/order/extendedsearch/results.html",
                provider_name="test",
            )
        assert "anubis_challenge" in body


def _pass_challenge(request: httpx.Request) -> Response:
    """Эмуляция ответа Anubis: проверяем PoW и выдаём cookie авторизации."""
    params = dict(request.url.params)
    data = CHALLENGE_PAYLOAD["challenge"]["randomData"]
    nonce = params["nonce"]
    expected = hashlib.sha256(f"{data}{nonce}".encode()).hexdigest()
    if expected != params["response"]:
        return Response(403, text="bad proof of work")
    response = Response(200, text="ok")
    response.headers["set-cookie"] = (
        "techaro.lol-anubis-auth-347ddb4a=token; Path=/; Secure"
    )
    return response
