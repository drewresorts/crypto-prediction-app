"""Market-data lookups.

* Pokemon TCG API (api.pokemontcg.io): card identity, artwork and TCGplayer raw
  market prices. Free; an optional POKEMONTCG_API_KEY raises the rate limit.
* PriceCharting API: recent graded sale prices by grade and grading company.
  Needs a paid PRICECHARTING_TOKEN; without one the app falls back to the
  multiplier model in config/pricing_model.json.
"""

from __future__ import annotations

import logging
import os
import re
import time
from functools import lru_cache
from typing import Dict, List, Optional

import httpx

log = logging.getLogger(__name__)

POKEMONTCG_URL = "https://api.pokemontcg.io/v2/cards"
PRICECHARTING_URL = "https://www.pricecharting.com/api/product"
TIMEOUT = httpx.Timeout(12.0)

# Preferred TCGplayer price variant when the caller does not say which printing it is.
VARIANT_ORDER = ["holofoil", "normal", "reverseHolofoil", "1stEditionHolofoil",
                 "1stEditionNormal", "unlimitedHolofoil", "unlimited"]

# PriceCharting keys (prices in cents) -> what they mean for trading cards.
PC_GENERIC = {
    "loose-price": "ungraded",
    "condition-9-price": "1", "condition-10-price": "2", "condition-13-price": "3",
    "condition-14-price": "4", "condition-15-price": "5", "condition-16-price": "6",
    "cib-price": "7", "new-price": "8", "graded-price": "9", "box-only-price": "9.5",
}
PC_SERVICE = {
    "manual-only-price": ("PSA", "10"),
    "bgs-10-price": ("BGS", "Pristine 10"),
    "condition-20-price": ("BGS", "Black Label 10"),
    "condition-17-price": ("CGC", "10"),
    "condition-19-price": ("CGC", "Pristine 10"),
    "condition-18-price": ("SGC", "10"),
    "condition-21-price": ("TAG", "10"),
}


def _quote(value: str) -> str:
    # The search API returns 500 for '&' inside a quoted phrase; fall back to a prefix wildcard.
    cleaned = re.sub(r'["\\]', "", value.strip())
    if "&" in cleaned:
        cleaned = cleaned.split("&")[0].strip() + "*"
        return cleaned.replace(" ", "\\ ")
    return '"%s"' % cleaned


def _search_pokemontcg(query: str, page_size: int = 30) -> List[dict]:
    headers = {}
    key = os.getenv("POKEMONTCG_API_KEY")
    if key:
        headers["X-Api-Key"] = key
    params = {"q": query, "pageSize": page_size, "orderBy": "-set.releaseDate"}
    for attempt in range(3):
        resp = httpx.get(POKEMONTCG_URL, params=params, headers=headers, timeout=TIMEOUT)
        if resp.status_code < 500 or attempt == 2:
            break
        time.sleep(0.5 * (attempt + 1))  # the public API returns sporadic 5xx
    resp.raise_for_status()
    return resp.json().get("data", [])


def _summarize_card(card: dict) -> dict:
    prices = (card.get("tcgplayer") or {}).get("prices") or {}
    release = (card.get("set") or {}).get("releaseDate") or ""
    year = None
    if release[:4].isdigit():
        year = int(release[:4])
    return {
        "id": card.get("id"),
        "name": card.get("name"),
        "set_name": (card.get("set") or {}).get("name"),
        "set_id": (card.get("set") or {}).get("id"),
        "number": card.get("number"),
        "printed_total": (card.get("set") or {}).get("printedTotal"),
        "rarity": card.get("rarity"),
        "release_year": year,
        "image": (card.get("images") or {}).get("small"),
        "image_large": (card.get("images") or {}).get("large"),
        "tcgplayer_url": (card.get("tcgplayer") or {}).get("url"),
        "prices_updated": (card.get("tcgplayer") or {}).get("updatedAt"),
        "variants": {k: v.get("market") or v.get("mid") for k, v in prices.items() if isinstance(v, dict)},
    }


@lru_cache(maxsize=512)
def find_card(name: str, set_name: str = "", number: str = "") -> List[dict]:
    """Best matches for a card, most specific query first."""
    name = (name or "").strip()
    if not name:
        return []
    raw_number = number or ""
    number = raw_number.split("/")[0].strip().lstrip("0") or raw_number.strip()
    attempts = []
    base = "name:%s" % _quote(name)
    if set_name and number:
        attempts.append("%s set.name:%s number:%s" % (base, _quote(set_name), _quote(number)))
    if number:
        attempts.append("%s number:%s" % (base, _quote(number)))
    if set_name:
        attempts.append("%s set.name:%s" % (base, _quote(set_name)))
    attempts.append(base)
    for query in attempts:
        try:
            cards = _search_pokemontcg(query)
        except httpx.HTTPError as exc:
            # The API rejects some characters (e.g. '&' in set names); try the looser queries.
            log.warning("pokemontcg lookup failed for %s: %s", query, exc)
            continue
        if cards:
            return _rank([_summarize_card(c) for c in cards], name, set_name, raw_number)
    return []


def _rank(cards: List[dict], name: str, set_name: str, number: str) -> List[dict]:
    """Put exact name / set / number matches first (the API matches phrases loosely,
    so "Base" also hits "Base Set 2")."""
    def norm(x: Optional[str]) -> str:
        return re.sub(r"[^a-z0-9]", "", (x or "").lower())

    total = number.split("/")[1].strip() if "/" in (number or "") else ""
    number = (number or "").split("/")[0]

    def key(card: dict):
        return (
            norm(card.get("set_name")) == norm(set_name) if set_name else False,
            norm(card.get("number")) == norm(number) if number else False,
            str(card.get("printed_total") or "") == total.lstrip("0") if total else False,
            norm(card.get("name")) == norm(name),
            bool(card.get("variants")),
        )

    return sorted(cards, key=key, reverse=True)


def pick_variant_price(card: dict, variant: Optional[str] = None) -> Optional[dict]:
    variants = {k: v for k, v in (card.get("variants") or {}).items() if v}
    if not variants:
        return None
    if variant:
        want = variant.replace(" ", "").replace("-", "").lower()
        for key, price in variants.items():
            if key.lower() == want or want in key.lower():
                return {"variant": key, "price": float(price)}
    for key in VARIANT_ORDER:
        if key in variants:
            return {"variant": key, "price": float(variants[key])}
    key, price = next(iter(variants.items()))
    return {"variant": key, "price": float(price)}


def pricecharting_enabled() -> bool:
    return bool(os.getenv("PRICECHARTING_TOKEN"))


@lru_cache(maxsize=512)
def pricecharting_prices(name: str, set_name: str = "", number: str = "") -> Optional[dict]:
    """Graded sale prices from PriceCharting, in dollars, or None."""
    token = os.getenv("PRICECHARTING_TOKEN")
    if not token or not name:
        return None
    query = " ".join(p for p in ["pokemon", set_name, name, (number or "").split("/")[0]] if p)
    try:
        resp = httpx.get(PRICECHARTING_URL, params={"t": token, "q": query}, timeout=TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("pricecharting lookup failed: %s", exc)
        return None
    if data.get("status") != "success":
        return None
    generic: Dict[str, float] = {}
    service: Dict[str, Dict[str, float]] = {}
    for key, grade in PC_GENERIC.items():
        if data.get(key):
            generic[grade] = data[key] / 100.0
    for key, (svc, label) in PC_SERVICE.items():
        if data.get(key):
            service.setdefault(svc, {})[label] = data[key] / 100.0
    return {
        "product": data.get("product-name"),
        "console": data.get("console-name"),
        "id": data.get("id"),
        "generic": generic,
        "service": service,
    }
