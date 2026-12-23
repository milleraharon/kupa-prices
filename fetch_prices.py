"""Download the latest full price and promotion files of each configured branch and write a compact JSON for the site.

The chains publish these files by law. Rami Levy and Osher Ad use a shared portal, where each chain has a public
username and no password. Shufersal (Yesh Hesed, Yesh Bashchuna) has its own open site, without a username.

Usage:
  python fetch_prices.py              # all branches in stores.json
  python fetch_prices.py osherad-034  # one branch
"""
from __future__ import annotations

import gzip
import html
import http.cookiejar
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STORES_FILE = ROOT / "stores.json"
OUT_DIR = ROOT / "out"
BASE = "https://url.publishedprices.co.il"
SHUFERSAL = "https://prices.shufersal.co.il"
USER_AGENT = "Mozilla/5.0 (kupa-pos price fetch)"
TOKEN_RE = re.compile(r'name="csrftoken" content="([^"]+)"')


def open_session(user: str):
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", USER_AGENT)]
    login_html = opener.open(BASE + "/login", timeout=60).read().decode("utf-8", "replace")
    token = TOKEN_RE.search(login_html).group(1)
    form = {"r": "", "username": user, "password": "", "Submit": "Sign in", "csrftoken": token}
    page = opener.open(BASE + "/login/user", data=urllib.parse.urlencode(form).encode(), timeout=60)
    page_html = page.read().decode("utf-8", "replace")
    match = TOKEN_RE.search(page_html)
    return opener, match.group(1) if match else token


def latest_file(opener, token: str, store: str, kind: str) -> str:
    form = {"sSearch": "", "iDisplayLength": "100000", "csrftoken": token, "cd": "/"}
    raw = opener.open(BASE + "/file/json/dir", data=urllib.parse.urlencode(form).encode(), timeout=120).read()
    names = [row["name"] for row in json.loads(raw).get("aaData", [])]
    # File name: PriceFull or PromoFull<chain>-<subchain>-<store>-<yyyymmdd>-<hhmmss>.gz
    wanted = sorted(n for n in names if n.startswith(kind) and n.split("-")[2:3] == [store])
    if not wanted:
        raise SystemExit(f"no {kind} file for store {store}")
    return wanted[-1]


def to_agorot(price: str) -> int:
    return int((Decimal(price) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def normalize_code(code: str) -> str:
    """Barcodes in the files sometimes lose leading zeros. Compare without them."""
    return code.strip().lstrip("0")


def parse_items(xml_bytes: bytes) -> dict[str, list]:
    text = xml_bytes.decode("utf-8-sig")
    root = ET.fromstring(text)
    items: dict[str, list] = {}
    clashes = []
    for item in root.iter():
        if item.tag.lower() != "item":
            continue
        fields = {child.tag.lower(): (child.text or "").strip() for child in item}
        code = normalize_code(fields.get("itemcode", ""))
        price = fields.get("itemprice", "")
        name = fields.get("itemname", "")
        if not code or not price or not name:
            continue
        weighted = 1 if fields.get("bisweighted") == "1" else 0
        entry = [name, to_agorot(price), weighted]
        if code in items and items[code] != entry:
            clashes.append(code)
        items[code] = entry
    # Finding 8: two codes that differ only in leading zeros. Drop both rather than show a price that may be wrong.
    for code in clashes:
        items.pop(code, None)
    print(f"  codes that clash without leading zeros, dropped: {len(clashes)}")
    return items


def local_time(value: str) -> str:
    """2026-12-23T00:00:00.000 -> 2026-12-23T00:00. The files use Israel time."""
    match = re.match(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d)", value)
    if not match:
        raise ValueError(f"unexpected promotion time: {value!r}")
    return f"{match.group(1)}T{match.group(2)}"


# Conditions that are written only in the description. Such a promotion is shown, but never computed.
CONDITION_RE = re.compile(r"קופון|אשראי|מועדון|מות\s*\d|מעל")
FIXED_PRICE_TYPES = {"1", "3", "10"}  # The price in the file is for all MinQty units.


def parse_promos(xml_bytes: bytes, items: dict[str, list]) -> list[dict]:
    """The rules are in README.md. Only products that the register can sell are kept."""
    def text(node, tag: str) -> str:
        return (node.findtext(tag) or "").strip()

    def rows(group) -> list[dict]:
        out = []
        for item in group.iter("PromotionItem"):
            price = text(item, "DiscountedPrice")
            out.append({
                "code": normalize_code(text(item, "ItemCode")), "type": text(item, "RewardType"),
                "qty": Decimal(text(item, "MinQty") or "0"), "price": to_agorot(price) if price else None,
                "max": Decimal(text(item, "MaxQty") or "0"),
            })
        return out

    promos: dict[tuple, dict] = {}
    count = {"computed": 0, "info": 0, "coupon": 0}
    for promo in ET.fromstring(xml_bytes.decode("utf-8-sig")).iter("Promotion"):
        if text(promo, "AdditionalIsCoupon") == "1":
            count["coupon"] += 1
            continue
        desc = " ".join(text(promo, "PromotionDescription").split())
        groups = [rows(g) for g in promo.iter("Group")]
        minimum = max([to_agorot(text(g, "MinPurchaseAmount") or "0") for g in promo.iter("Group")], default=0)
        limit = int(Decimal(text(promo, "RedemptionLimit") or "0"))
        days = set(filter(None, text(promo, "PromotionDays").split(",")))
        base = {"d": desc, "s": local_time(text(promo, "PromotionStartDateTime")), "e": local_time(text(promo, "PromotionEndDateTime"))}
        special = (
            text(promo, "ClubID").split(" ")[0] != "0"
            or bool(text(promo, "AdditionalRestrictions"))
            or (days and len(days) < 7)
            or bool(CONDITION_RE.search(desc) and not (minimum and "מעל" in desc and not re.search(r"קופון|אשראי|מועדון|מות\s*\d", desc)))
        )
        free = 0
        parts = groups[0] if groups else []
        if len(groups) == 2:
            first, second = groups
            if not any(r["code"] for r in first) and minimum:
                parts = second  # "Buy for 75, get this price": the first group is only the purchase amount.
            elif {r["code"] for r in first} == {r["code"] for r in second} and all(r["price"] == 0 for r in second):
                free = int(second[0]["qty"])
                parts = [{**r, "qty": r["qty"] + second[0]["qty"], "price": 0, "type": "1"} for r in first]
            else:
                special, parts = True, first + second
        elif len(groups) > 2:
            special, parts = True, [r for g in groups for r in g]

        # One promotion may hold several prices. Each price is its own entry.
        split: dict[tuple, list[str]] = {}
        for r in parts:
            if r["code"] not in items or items[r["code"]][2]:
                continue
            computable = not special and r["price"] is not None and r["qty"] >= 1 and r["qty"] % 1 == 0 and (
                r["type"] in FIXED_PRICE_TYPES or (r["type"] == "2" and r["qty"] == 1)) and (r["price"] > 0 or free)
            if computable:
                uses = int(r["max"] // r["qty"]) if r["max"] else 0
                key = (int(r["qty"]), r["price"], min(x for x in (limit, uses) if x) if limit or uses else 0)
            else:
                key = ()
            split.setdefault(key, []).append(r["code"])
        for key, codes in split.items():
            codes = sorted(set(codes))
            entry = dict(base, items=codes)
            if key:
                qty, price, uses = key
                if not free and price >= qty * max(items[c][1] for c in codes):
                    continue  # Not cheaper than the regular price.
                entry.update(q=qty, p=price)
                entry.update({k: v for k, v in (("lim", uses), ("min", minimum), ("free", free)) if v})
            else:
                entry["info"] = 1
            same = tuple(sorted((k, str(v)) for k, v in entry.items() if k != "d"))
            if same not in promos:
                promos[same] = entry
                count["computed" if key else "info"] += 1
    print(f"  promotions: {count}")
    return list(promos.values())


def download_portal(branch: dict) -> list[tuple[str, bytes]]:
    opener, token = open_session(branch["user"])
    out = []
    for kind in ("PriceFull", "PromoFull"):
        file_name = latest_file(opener, token, branch["store"], kind)
        with opener.open(BASE + "/file/d/" + urllib.parse.quote(file_name), timeout=300) as resp:
            out.append((file_name, resp.read()))
    return out


def download_shufersal(branch: dict) -> list[tuple[str, bytes]]:
    def get(url: str) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=60) as resp:
            return resp.read()

    out = []
    # catID=2 is the list of full price files, catID=4 of full promotion files.
    for kind, category in (("PriceFull", 2), ("PromoFull", 4)):
        url = f"{SHUFERSAL}/FileObject/UpdateCategory?catID={category}&storeId={int(branch['store'])}"
        page = get(url).decode("utf-8", "replace")
        links = {}
        for href in re.findall(r'href="(https://[^"]+)"', page):
            match = re.search(rf"/({kind}[^/?]+\.gz)", href)
            if match and match.group(1).split("-")[1:3] == [branch["subchain"], branch["store"]]:
                links[match.group(1)] = html.unescape(href)
        if not links:
            raise SystemExit(f"no {kind} file for store {branch['store']}")
        file_name = max(links)
        out.append((file_name, get(links[file_name])))
    return out


def published_at(file_name: str) -> str:
    stamp = re.search(r"-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)\d\d\.", file_name)
    return "{2}.{1}.{0} {3}:{4}".format(*stamp.groups()) if stamp else ""


def fetch(branch: dict) -> Path:
    download = download_shufersal if branch.get("source") == "shufersal" else download_portal
    (file_name, data), (promo_name, promo_data) = download(branch)
    items = parse_items(gzip.decompress(data))
    if len(items) < 1000:
        raise SystemExit(f"{branch['id']}: only {len(items)} items, the old price list is kept")
    promos = parse_promos(gzip.decompress(promo_data), items)
    if len(promos) < 100:
        raise SystemExit(f"{branch['id']}: only {len(promos)} promotions, the old price list is kept")
    out = {
        "id": branch["id"],
        "label": branch["label"],
        "sourceFile": file_name,
        "published": published_at(file_name),
        "promosFile": promo_name,
        "promosPublished": published_at(promo_name),
        "fetchedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "items": items,
        "promos": promos,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUT_DIR / f"{branch['id']}.json"
    target.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{branch['id']}: {len(items)} items from {file_name} -> {target.relative_to(ROOT)}")
    return target


def main(argv: list[str]) -> None:
    branches = json.loads(STORES_FILE.read_text(encoding="utf-8"))
    chosen = [b for b in branches if not argv or b["id"] in argv]
    if not chosen:
        raise SystemExit("unknown branch id")
    for branch in chosen:
        fetch(branch)
    public = [{"id": b["id"], "label": b["label"]} for b in branches]
    (OUT_DIR / "stores.json").write_text(json.dumps(public, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
