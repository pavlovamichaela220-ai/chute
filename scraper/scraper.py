import json
import re
import time
import unicodedata
from html import unescape
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.kupi.cz"

SHOPS = [
    "Globus",
    "Tesco",
    "Lidl",
    "Kaufland",
    "Albert",
    "BILLA",
    "Penny",
    "COOP",
    "TERNO",
    "FLOP",
    "Košík.cz",
    "Rohlik.cz",
    "Makro",
    "JIP",
]

SCRAPER_DIR = Path(__file__).parent
CACHE_FILE = SCRAPER_DIR / "cache_offers.json"
LIVE_JSON_FILE = SCRAPER_DIR / "offers_live.json"

DEFAULT_INGREDIENTS = [
    "česnek", "brambory", "vývar", "majoránka", "pečivo",
    "drcená rajčata", "cibule", "bazalka", "olivový olej",
    "hovězí maso", "mrkev", "celer", "petržel", "nudle",
    "dýně hokaido", "šalotka", "zázvor", "máslo", "lískové ořechy",
    "špagety", "chilli", "petrželka", "parmezán",
    "penne", "tuňák", "citron", "kapary",
    "smetana", "eidam", "čedar", "tymián",
    "mouka", "žloutky", "pecorino", "vejce", "sádlo",
    "hovězí zadní", "knedlík", "kachní prsa", "červené víno",
    "mléko", "tvaroh", "skořice", "droždí", "borůvky", "cukr",
    "listové těsto", "vanilka", "šlehačka", "paprika červená"
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.8",
}


def slugify_cs(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.lower().strip())
    without_accents = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    without_accents = without_accents.replace("đ", "d").replace("ł", "l")
    return re.sub(r"[^a-z0-9]+", "-", without_accents).strip("-")


def _load_cache() -> dict:
    if CACHE_FILE.exists():
        try:
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_cache(cache: dict) -> None:
    try:
        CACHE_FILE.write_text(
            json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass


def _detect_shop(el, fallback_text: str) -> str:
    extra_parts = [fallback_text]
    for tag in el.find_all(["img", "a", "span", "div"]):
        for attr in ("alt", "title", "data-shop", "data-store"):
            val = tag.get(attr)
            if val:
                extra_parts.append(str(val))
    combined = " ".join(extra_parts).lower()
    for shop in SHOPS:
        if re.search(rf"(?<![a-z0-9]){re.escape(shop.lower())}(?![a-z0-9])", combined):
            return shop
    return "Akce Supermarket"


def _parse_price(text: str):
    match = re.search(r"(\d{1,4}(?:[\s\u00a0.,]\d{1,2})?)\s*Kč", text)
    if not match:
        return None
    raw = match.group(1).replace(" ", "").replace("\u00a0", "").replace(",", ".")
    try:
        val = float(raw)
        return val if 0.5 <= val <= 50000 else None
    except ValueError:
        return None


def _extract_offers_from_html(html_text: str, page_url: str) -> list:
    soup = BeautifulSoup(unescape(html_text), "html.parser")
    offers = []

    candidates = soup.select(
        '[class*="discount"], [class*="offer"], [class*="product"], [class*="item"], tr, li'
    )
    seen_blocks = set()

    for el in candidates:
        block_text = " ".join(el.get_text(" ", strip=True).split())
        if not block_text or "Kč" not in block_text or len(block_text) > 500:
            continue
        if block_text in seen_blocks:
            continue
        seen_blocks.add(block_text)

        price = _parse_price(block_text)
        if price is None:
            continue

        shop = _detect_shop(el, block_text)
        valid_match = re.search(
            r"(plat[íi]\s*(?:do\s*)?(?:[0-9]{1,2}\.[0-9]{1,2}\.?|dnes|z[íi]tra))",
            block_text,
            re.IGNORECASE,
        )
        valid_until = valid_match.group(1) if valid_match else "akční nabídka"

        unit_match = re.search(
            r"(\d+(?:[.,]\d+)?\s*(?:kg|g|l|ml|ks))\b", block_text, re.IGNORECASE
        )
        unit = unit_match.group(1) if unit_match else "1 bal."

        link_el = el.find("a", href=True)
        offer_url = urljoin(page_url, link_el["href"]) if link_el else page_url

        offers.append(
            {
                "shop": shop,
                "price": price,
                "unit": unit,
                "valid_until": valid_until,
                "url": offer_url,
                "source_page": page_url,
            }
        )

    return offers


def build_candidate_urls(item_key: str) -> list:
    clean = " ".join(item_key.lower().strip().split())
    slug = slugify_cs(clean)
    urls = []
    if slug:
        urls.append(f"{BASE_URL}/slevy/{slug}")
        urls.append(f"{BASE_URL}/sleva/{slug}")
    urls.append(f"{BASE_URL}/hledej?f={quote(clean)}")
    return urls


def search_kupi_for_item(item_key: str, cache_ttl_seconds: int = 0) -> list:
    product_clean = " ".join(item_key.lower().strip().split())
    if not product_clean:
        return []

    cache = _load_cache()
    now = time.time()
    cached = cache.get(product_clean)
    if cache_ttl_seconds > 0 and cached and (now - cached.get("ts", 0)) < cache_ttl_seconds:
        return cached.get("offers", [])

    all_offers = []

    for candidate_url in build_candidate_urls(product_clean):
        try:
            resp = requests.get(candidate_url, headers=HEADERS, timeout=10)
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            parsed = _extract_offers_from_html(resp.text, resp.url)
            if parsed:
                all_offers.extend(parsed)
                if "/slevy/" in resp.url or "/sleva/" in resp.url:
                    break
        except Exception as exc:
            print(f"[scraper] Chyba u '{candidate_url}': {exc}")

    if not all_offers:
        return cached.get("offers", []) if cached else []

    unique_offers = {}
    for offer in all_offers:
        key = (offer["shop"], offer["price"], offer["unit"])
        if key not in unique_offers:
            unique_offers[key] = offer

    sorted_offers = sorted(unique_offers.values(), key=lambda x: x["price"])[:20]

    cache[product_clean] = {"ts": now, "offers": sorted_offers}
    _save_cache(cache)
    return sorted_offers


def build_live_json(items: Optional[list] = None, cache_ttl_seconds: int = 0) -> dict:
    target_items = items or DEFAULT_INGREDIENTS
    ingredients_map = {}
    for item in target_items:
        key = " ".join(item.lower().strip().split())
        if not key:
            continue
        offers = search_kupi_for_item(key, cache_ttl_seconds=cache_ttl_seconds)
        ingredients_map[key] = offers[:6]

    payload = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ingredients": ingredients_map,
    }
    LIVE_JSON_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return payload


if __name__ == "__main__":
    data = build_live_json(cache_ttl_seconds=0)
    print(f"Vygenerováno {len(data['ingredients'])} surovin do {LIVE_JSON_FILE.name} ({data['updated_at']})")
    for sample in ["brambory", "paprika červená"]:
        print(f"  {sample}:", data["ingredients"].get(sample, [])[:2])
