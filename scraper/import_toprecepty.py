import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data/recipes.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.8",
}


def load_recipes_db() -> dict:
    if DATA_PATH.exists():
        try:
            loaded = json.loads(DATA_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for cat in ["Polévky", "Těstoviny", "Tradiční", "Sladké"]:
                    loaded.setdefault(cat, [])
                return loaded
        except Exception:
            pass
    return {"Polévky": [], "Těstoviny": [], "Tradiční": [], "Sladké": []}


def clean_lines(raw_lines: list) -> list:
    out = []
    seen = set()
    for line in raw_lines:
        txt = re.sub(r"\s+", " ", (line or "")).strip()
        if not txt or len(txt) < 2:
            continue
        key = txt.lower()
        if key not in seen:
            seen.add(key)
            out.append(txt)
    return out


def format_steps(step_lines: list) -> str:
    formatted = []
    for idx, step in enumerate(step_lines, start=1):
        clean_step = re.sub(r"^\d+[\.)]\s*", "", step).strip()
        if clean_step:
            formatted.append(f"{idx}. {clean_step}")
    return "\n\n".join(formatted)


def parse_toprecepty(url: str) -> Optional[dict]:
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text() or ""
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        candidates = data if isinstance(data, list) else [data]
        for item in candidates:
            if isinstance(item, dict) and item.get("@graph"):
                candidates.extend(item["@graph"])
        for obj in candidates:
            if not isinstance(obj, dict):
                continue
            rtype = obj.get("@type")
            types = [rtype] if isinstance(rtype, str) else (rtype or [])
            if "Recipe" in types:
                title = re.sub(r"\s+", " ", str(obj.get("name") or "")).strip()
                ing_list = clean_lines(obj.get("recipeIngredient") or [])
                raw_inst = obj.get("recipeInstructions") or []
                step_lines = []
                if isinstance(raw_inst, str):
                    step_lines = clean_lines(raw_inst.split("\n"))
                elif isinstance(raw_inst, list):
                    for st in raw_inst:
                        if isinstance(st, str):
                            step_lines.extend(clean_lines([st]))
                        elif isinstance(st, dict):
                            step_lines.extend(clean_lines([st.get("text") or st.get("name") or ""]))
                if title and ing_list and step_lines:
                    return {
                        "name": title,
                        "ingredients": ", ".join(ing_list),
                        "steps": format_steps(step_lines),
                        "source_url": url,
                    }

    h1 = soup.find("h1")
    title = re.sub(r"\s+", " ", h1.get_text(" ", strip=True)).strip() if h1 else ""

    ing_lines = []
    for sel in [
        "[class*='ingredient'] li",
        "[class*='suroviny'] li",
        "table[class*='suroviny'] tr",
    ]:
        found = [el.get_text(" ", strip=True) for el in soup.select(sel)]
        ing_lines = clean_lines(found)
        if ing_lines:
            break

    step_lines = []
    for sel in [
        "[class*='postup'] p",
        "[class*='postup'] li",
        "[class*='preparation'] p",
        "[class*='preparation'] li",
    ]:
        found = [el.get_text(" ", strip=True) for el in soup.select(sel)]
        step_lines = clean_lines(found)
        if step_lines:
            break

    if not title or not ing_lines or not step_lines:
        return None

    return {
        "name": title,
        "ingredients": ", ".join(ing_lines),
        "steps": format_steps(step_lines),
        "source_url": url,
    }


def collect_items(args) -> List[Tuple[str, str]]:
    items: List[Tuple[str, str]] = []
    default_level = args.level or "Domácí"
    for u in args.urls:
        items.append((default_level, u.strip()))
    if args.file and args.file.exists():
        for line in args.file.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if "|" in s:
                lvl_part, url_part = s.split("|", 1)
                lvl_clean = lvl_part.strip()
                if lvl_clean not in ("Snadné", "Domácí", "Profi"):
                    lvl_clean = default_level
                items.append((lvl_clean, url_part.strip()))
            else:
                items.append((default_level, s))
    return items


def main():
    parser = argparse.ArgumentParser(description="Stáhne ověřené recepty z Toprecepty.cz do data/recipes.json")
    parser.add_argument("--category", required=True, choices=["Polévky", "Těstoviny", "Tradiční", "Sladké"])
    parser.add_argument("--level", choices=["Snadné", "Domácí", "Profi"])
    parser.add_argument("--urls", nargs="*", default=[], help="Seznam URL na toprecepty.cz")
    parser.add_argument("--file", type=Path, help="Textový soubor s URL (nebo UROVEN|URL) na řádku")
    parser.add_argument("--delay", type=float, default=1.0, help="Pauza mezi požadavky v sekundách")
    args = parser.parse_args()

    items = collect_items(args)
    if not items:
        print("Chyba: zadej --urls <odkazy> nebo --file <soubor.txt>.", file=sys.stderr)
        sys.exit(1)

    db = load_recipes_db()
    existing_names = {
        str(item.get("name", "")).strip().lower()
        for cat_items in db.values()
        for item in cat_items
    }

    added = []
    failed = []

    for idx, (lvl, url) in enumerate(items):
        try:
            parsed = parse_toprecepty(url)
            if not parsed:
                failed.append((url, "Nepodařilo se vytáhnout název, suroviny nebo postup."))
                continue
            key = parsed["name"].lower()
            if key in existing_names:
                failed.append((url, f"Duplicitní název: {parsed['name']}"))
                continue

            entry = {
                "id": f"tr_{abs(hash(url)) % 10000000}",
                "level": lvl,
                "name": parsed["name"],
                "shortDesc": f"{lvl} · Zdroj: {url}",
                "basePortions": 4,
                "author": "Toprecepty.cz",
                "ingredients": parsed["ingredients"],
                "steps": parsed["steps"],
                "comments": [],
            }
            db[args.category].append(entry)
            existing_names.add(key)
            added.append(parsed)
            print(f"[OK] {parsed['name']} ({args.category} / {lvl})")
        except Exception as exc:
            failed.append((url, str(exc)))
            print(f"[CHYBA] {url} -> {exc}")

        if idx < len(items) - 1:
            time.sleep(args.delay)

    DATA_PATH.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nHotovo: přidáno {len(added)} receptů, selhalo/přeskočeno {len(failed)}.")
    if failed:
        print("\nNepodařilo se zpracovat:")
        for u, reason in failed:
            print(f" - {u}: {reason}")


if __name__ == "__main__":
    main()
