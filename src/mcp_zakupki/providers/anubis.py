"""Anubis (proof-of-work) — обход антибот-защиты zakupki.gov.ru.

Сайт госзакупок закрыт middleware Anubis (https://github.com/TecharoHQ/anubis):
вместо страницы клиент получает HTML-задание, где в теге
`<script id="anubis_challenge">` лежит JSON:

    {"rules": {"algorithm": "fast", "difficulty": 5},
     "challenge": {"id": "...", "randomData": "<hex>", ...}}

Официальный клиент (браузер) считает proof-of-work —
`sha256(randomData + str(nonce))` с `difficulty` ведущими нулевыми
ниблами, — и обменивает решение на cookie `techaro.lol-anubis-auth-*`
запросом `/.within.website/x/cmd/anubis/api/pass-challenge`.

Здесь реализован тот же протокол на Python: без cookie любой запрос к
zakupki.gov.ru отдаёт страницу-задание вместо данных, и парсер ЕИС
падает с `ParseError` («ЕИС не вернула распознаваемую страницу
результатов поиска»). Задание общедоступно и выдаётся каждому посетителю
включая браузеры — мы просто повторяем то, что делает штатный клиент.

Cookie выдаётся на ограниченное время; при следующем вызове сервер
снова отдаёт задание, и цикл повторяется автоматически.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass

from selectolax.parser import HTMLParser

logger = logging.getLogger(__name__)

_CHALLENGE_ID = "anubis_challenge"
_BASE_PREFIX_ID = "anubis_base_prefix"
_PASS_CHALLENGE_PATH = "/.within.website/x/cmd/anubis/api/pass-challenge"

# Anubis отдаёт страницу-задание маленькой (обычно < 20 КБ) и с `text/html`.
_MAX_CHALLENGE_BYTES = 512 * 1024


@dataclass(frozen=True)
class AnubisChallenge:
    """Разобранное задание Anubis."""

    id: str
    random_data: str
    difficulty: int
    algorithm: str
    base_prefix: str


def parse_challenge(html: str) -> AnubisChallenge | None:
    """Разобрать страницу-задание Anubis. None — страница обычная."""
    if _CHALLENGE_ID not in html:
        return None
    tree = HTMLParser(html)
    node = tree.css_first(f"#{_CHALLENGE_ID}")
    if node is None:
        return None
    try:
        payload = json.loads(node.text())
    except (ValueError, TypeError):
        return None
    challenge = payload.get("challenge") or {}
    rules = payload.get("rules") or {}
    random_data = challenge.get("randomData")
    difficulty = rules.get("difficulty")
    if not random_data or not isinstance(difficulty, int):
        return None
    prefix_node = tree.css_first(f"#{_BASE_PREFIX_ID}")
    base_prefix = ""
    if prefix_node is not None:
        try:
            base_prefix = json.loads(prefix_node.text()) or ""
        except (ValueError, TypeError):
            base_prefix = ""
    return AnubisChallenge(
        id=str(challenge.get("id") or ""),
        random_data=str(random_data),
        difficulty=difficulty,
        algorithm=str(rules.get("algorithm") or "fast"),
        base_prefix=base_prefix.rstrip("/"),
    )


def solve_proof_of_work(
    random_data: str,
    difficulty: int,
    *,
    max_nonce: int = 1 << 26,
) -> tuple[str, int]:
    """Найти nonce, для которого sha256(randomData+nonce) начинается с нулей.

    Возвращает (hex-хеш, nonce). Хеш должен содержать `difficulty` ведущих
    нулевых ниблов — ровно та же проверка, что делает worker Anubis.
    """
    if difficulty <= 0:
        raise ValueError("difficulty должен быть положительным")
    full_bytes, extra_nibble = divmod(difficulty, 2)
    zero_prefix = b"\x00" * full_bytes
    prefix = random_data.encode()
    sha256 = hashlib.sha256
    for nonce in range(max_nonce):
        digest = sha256(prefix + str(nonce).encode()).digest()
        if digest[:full_bytes] != zero_prefix:
            continue
        if extra_nibble and (digest[full_bytes] >> 4) != 0:
            continue
        return digest.hex(), nonce
    raise RuntimeError(
        f"proof-of-work не решён за {max_nonce} попыток (difficulty={difficulty})"
    )


async def solve_and_authenticate(
    client,
    challenge: AnubisChallenge,
    *,
    origin: str = "",
) -> bool:
    """Посчитать PoW и обменять его на cookie авторизации Anubis.

    `origin` — корень сайта, отвечающего на запрос (scheme://host), чтобы
    адрес `pass-challenge` был абсолютным.

    True — cookie получен, клиент может повторить исходный запрос.
    """
    started = asyncio.get_running_loop().time()
    hash_hex, nonce = await asyncio.to_thread(
        solve_proof_of_work, challenge.random_data, challenge.difficulty
    )
    elapsed_ms = int((asyncio.get_running_loop().time() - started) * 1000)
    logger.info(
        "Anubis: решён PoW (difficulty=%s, nonce=%s, %s ms)",
        challenge.difficulty, nonce, elapsed_ms,
    )
    url = f"{origin.rstrip('/')}{challenge.base_prefix}{_PASS_CHALLENGE_PATH}"
    params = {
        "id": challenge.id,
        "response": hash_hex,
        "nonce": str(nonce),
        "redir": "/",
        "elapsedTime": str(elapsed_ms),
    }
    try:
        response = await client.get(url, params=params)
    except Exception as exc:  # pragma: no cover - сетевой сбой
        logger.warning("Anubis: не удалось обменять PoW на cookie — %s", exc)
        return False
    if response.status_code >= 400:
        logger.warning("Anubis: pass-challenge вернул HTTP %s", response.status_code)
        return False
    return any(name.startswith("techaro.lol-anubis-auth") for name in client.cookies)


def looks_like_challenge(response) -> bool:
    """Похоже ли тело ответа на страницу-задание Anubis."""
    content_type = response.headers.get("content-type", "")
    if "text/html" not in content_type:
        return False
    if len(response.content) > _MAX_CHALLENGE_BYTES:
        return False
    return _CHALLENGE_ID in response.text


__all__ = [
    "AnubisChallenge",
    "looks_like_challenge",
    "parse_challenge",
    "solve_and_authenticate",
    "solve_proof_of_work",
]
