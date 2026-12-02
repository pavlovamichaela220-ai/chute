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
    "bazalka", "bazalkové pesto", "borůvky", "brambor", "brambory", "bylinky", "bílky", "bílé víno", "candát", "cannelloni", "celer", "cherry rajčata", "chilli", "cibule", "citron", "citrony", "cuketa", "cukr", "cukr na krustu", "cukr navíc", "cukrářské piškoty", "drcená rajčata", "droždí", "drůbeží játra", "drůbeží maso", "dýně hokaido", "dětská krupička", "eidam", "espresso", "fazole", "fusilli", "guanciale", "hlíva ústřičná", "houby", "hovězí líčka", "hovězí maso", "hořká čokoláda", "hořčice", "hrášek", "imeta", "jablka", "jablko", "játra", "kachní prsa", "kachní stehna", "kakao", "kapary", "kapr", "klobása", "kmín", "knedlík", "kokosové mléko", "kopr", "krevety", "králík", "kukuřičný škrob", "kuře", "kuřecí maso", "kuřecí řízky", "kysané zelí", "lanýžové máslo", "linguine", "listové těsto", "losos", "lískové ořechy", "majoránka", "mandle", "mascarpone", "mletá paprika", "mleté hovězí maso", "mléko", "mouka", "moučkový cukr", "mozzarella", "mrkev", "mrkev a cuketa", "mušle vongole", "máslo", "máslo a kakao na formičky", "máslo na formu", "máslo navíc", "máta", "nudle", "ocet", "olej", "olivový olej", "ovoce", "ořechový olej", "pancetta", "parmezán", "pecorino", "penne", "pepř", "perník", "petržel", "petrželka", "pečivo", "pivo", "polohrubá mouka", "povidla", "prášek do pečiva", "pórek", "rajčata", "rajčatová omáčka", "ricotta", "rozinky", "rýže", "skořice", "smetana", "strouhanka", "sádlo", "sýr", "sůl", "tagliatelle", "tuňák", "tvaroh", "tymián", "těstoviny", "uzené maso", "vanilkový lusk"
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
    return "Supermarket"


def _parse_offer_price(text: str):
    cleaned = re.sub(
        r"\d{1,4}(?:[\s\u00a0.,]\d{1,2})?\s*Kč\s*/\s*\d*\s*(?:kg|g|l|ml|ks)",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    matches = re.findall(r"(\d{1,4}(?:[\s\u00a0.,]\d{1,2})?)\s*Kč", cleaned)
    if not matches:
        matches = re.findall(r"(\d{1,4}(?:[\s\u00a0.,]\d{1,2})?)\s*Kč", text)
    for raw_num in matches:
        raw = raw_num.replace(" ", "").replace("\u00a0", "").replace(",", ".")
        try:
            val = float(raw)
            if 1.0 <= val <= 5000:
                return round(val, 2)
        except ValueError:
            continue
    return None


def _extract_offers_from_html(html_text: str, page_url: str, fetched_at: str) -> list:
    soup = BeautifulSoup(unescape(html_text), "html.parser")
    offers = []

    candidates = soup.select(
        '[class*="discount"], [class*="offer"], [class*="product"], [class*="item"], tr, li'
    )
    seen_blocks = set()

    for el in candidates:
        block_text = " ".join(el.get_text(" ", strip=True).split())
        if not block_text or "Kč" not in block_text or len(block_text) > 420:
            continue
        if block_text in seen_blocks:
            continue
        seen_blocks.add(block_text)

        price = _parse_offer_price(block_text)
        if price is None:
            continue

        shop = _detect_shop(el, block_text)
        valid_match = re.search(
            r"(plat[íi]\s*(?:do\s*)?(?:[0-9]{1,2}\.[0-9]{1,2}\.?|dnes|z[íi]tra))",
            block_text,
            re.IGNORECASE,
        )
        valid_until = valid_match.group(1) if valid_match else "aktuální sleva"

        unit_match = re.search(
            r"(\d+(?:[.,]\d+)?\s*(?:kg|g|l|ml|ks))\b", block_text, re.IGNORECASE
        )
        unit = unit_match.group(1) if unit_match else "balení"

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
                "fetched_at": fetched_at,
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
    first_word = clean.split(" ")[0] if " " in clean else ""
    if first_word and first_word != clean:
        first_slug = slugify_cs(first_word)
        if first_slug:
            urls.append(f"{BASE_URL}/slevy/{first_slug}")
        urls.append(f"{BASE_URL}/hledej?f={quote(first_word)}")
    return urls


def _deduplicate_offers(offers: list) -> list:
    ordered = sorted(
        offers,
        key=lambda x: (x["price"], 1 if x.get("shop") == "Supermarket" else 0),
    )
    by_price_unit = {}
    for offer in ordered:
        key = (offer["price"], offer["unit"])
        existing = by_price_unit.get(key)
        if not existing:
            by_price_unit[key] = offer
        elif existing.get("shop") == "Supermarket" and offer.get("shop") != "Supermarket":
            by_price_unit[key] = offer
    return sorted(by_price_unit.values(), key=lambda x: x["price"])[:20]


def search_kupi_for_item(item_key: str, cache_ttl_seconds: int = 0) -> list:
    product_clean = " ".join(item_key.lower().strip().split())
    if not product_clean:
        return []

    all_offers = []

    for candidate_url in build_candidate_urls(product_clean):
        try:
            resp = requests.get(candidate_url, headers=HEADERS, timeout=10)
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            fetched_stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            parsed = _extract_offers_from_html(resp.text, resp.url, fetched_stamp)
            if parsed:
                all_offers.extend(parsed)
                if len(_deduplicate_offers(all_offers)) >= 3 and (
                    "/slevy/" in resp.url or "/sleva/" in resp.url
                ):
                    break
        except Exception as exc:
            print(f"[scraper] Chyba u '{candidate_url}': {exc}")

    if not all_offers:
        return []

    return _deduplicate_offers(all_offers)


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
    print(f"Live data Kupi.cz ({data['updated_at']}) — uloženo {len(data['ingredients'])} surovin")
    for sample in ["brambory", "paprika červená"]:
        print(f"  {sample}:", data["ingredients"].get(sample, [])[:2])
