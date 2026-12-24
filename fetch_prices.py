"""Download and parse the full price and promotion files of one supermarket branch. Used by update.py.

The chains publish these files by law. Rami Levy and Osher Ad use a shared portal, where each chain has a public
username and no password. Shufersal (Yesh Hesed, Yesh Bashchuna) has its own open site, without a username.
"""
from __future__ import annotations

import gzip
import html
import http.cookiejar
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from decimal import Decimal, ROUND_HALF_UP

MIN_ITEMS = 1000
MIN_PROMOS = 100
MAX_BAD = 0.01  # Share of broken rows that is skipped. More than that means the file format changed.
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
    raw = opener.open(BASE + "/file/json/dir", data=urllib.parse.urlencode(form).encode(), timeout=60).read()
    names = [row["name"] for row in json.loads(raw).get("aaData", [])]
    # File name: PriceFull or PromoFull<chain>-<subchain>-<store>-<yyyymmdd>-<hhmmss>.gz
    wanted = sorted(n for n in names if n.startswith(kind) and n.split("-")[2:3] == [store])
    if not wanted:
        raise ValueError(f"no {kind} file for store {store}")
    return wanted[-1]


def to_agorot(price: str) -> int:
    return int((Decimal(price) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def normalize_code(code: str) -> str:
    """Barcodes in the files sometimes lose leading zeros. Compare without them."""
    return code.strip().lstrip("0")


def package_size(quantity: str, measure: str) -> list:
    """[amount, kind] of one package, or []. Kinds: g grams, m millilitres, t metres, u units. The price for 100 grams in
    the files is not used, because one chain has it wrong for liquids."""
    try:
        amount = Decimal(quantity)
    except ArithmeticError:
        return []
    if not amount.is_finite():
        return []
    text = measure.replace("''", '"')
    if "קילו" in text or 'ק"ג' in text:
        kind, amount = "g", amount * 1000
    elif "גרם" in text:
        kind = "g"
    elif "מיליליטר" in text or 'מ"ל' in text:
        kind = "m"
    elif "ליטר" in text:
        kind, amount = "m", amount * 1000
    elif "מטר" in text:
        kind = "t"
    elif "יחיד" in text:
        kind = "u"
    else:
        return []
    # Outside these limits the row holds a default value and not the real size.
    low, high = {"g": (5, 30000), "m": (5, 30000), "t": (1, 1000), "u": (2, 1000)}[kind]
    if not low <= amount <= high:
        return []
    amount = round(float(amount), 1)
    return [int(amount) if amount == int(amount) else amount, kind]


def check_bad(kind: str, bad: int, total: int) -> None:
    if bad:
        print(f"  broken {kind}, skipped: {bad} of {total}")
    if bad > total * MAX_BAD:
        raise ValueError(f"{bad} of {total} {kind} are broken")


def parse_items(xml_bytes: bytes) -> dict[str, list]:
    text = xml_bytes.decode("utf-8-sig")
    root = ET.fromstring(text)
    items: dict[str, list] = {}
    clashes = []
    bad = total = 0
    for item in root.iter():
        if item.tag.lower() != "item":
            continue
        fields = {child.tag.lower(): (child.text or "").strip() for child in item}
        code = normalize_code(fields.get("itemcode", ""))
        price = fields.get("itemprice", "")
        name = fields.get("itemname", "")
        if not code or not price or not name:
            continue
        total += 1
        try:
            agorot = to_agorot(price)
        except (ValueError, ArithmeticError):
            bad += 1
            continue
        if agorot <= 0:
            continue
        weighted = 1 if fields.get("bisweighted") == "1" else 0
        entry = [name, agorot, weighted, *package_size(fields.get("quantity", ""), fields.get("unitofmeasure", ""))]
        if code in items and items[code][:3] != entry[:3]:
            clashes.append(code)
        items[code] = entry
    check_bad("products", bad, total)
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


# The limit in kilograms, at the end of the description: "מוגבל ל3", "מוג 4", "מו3", "מ9", "מוגבל 3 ק ג".
KG_LIMIT_RE = re.compile(r"מ(?:ו(?:ג(?:בל)?)?)?\s*ל?\s*(\d{1,2})(?:\s*ק\W?ג)?\s*$")
MAX_KG_LIMIT = 10  # A larger number in the file is not in kilograms.


def weight_terms(row: dict, desc: str, limit: int) -> tuple | None:
    """(agorot per kilogram, from how many grams, up to how many grams) of a promotion on a weighted product.
    None when the file is not clear. The price in the file is for the minimum weight, or for a kilogram when there is none."""
    per_kg, price, qty = row["mida"], row["price"], row["qty"]
    if not per_kg or not price or qty <= 0 or row["type"] not in FIXED_PRICE_TYPES:
        return None
    open_weight = qty <= Decimal("0.1")
    if abs(per_kg - (price if open_weight else price / qty)) > 2:
        return None
    written = KG_LIMIT_RE.search(desc)
    in_file = [int(n) for n in (row["max"], limit) if n]
    if written:
        kg = int(written.group(1))
        # One chain writes 3 kilograms as 30, and 4 as 4000.
        if not kg or any(n not in (kg, kg * 10, kg * 1000) for n in in_file):
            return None
    else:
        kg = min(in_file, default=0)
        if kg > MAX_KG_LIMIT:
            return None
    start = 0 if open_weight else int(qty * 1000)
    if kg and kg * 1000 < start:
        return None
    return per_kg, start, kg * 1000


def parse_promos(xml_bytes: bytes, items: dict[str, list], weighted: bool = False) -> list[dict]:
    """The promotions of products that are sold by the unit, or with weighted=True, of those that are sold by weight."""
    def text(node, tag: str) -> str:
        return (node.findtext(tag) or "").strip()

    def rows(group) -> list[dict]:
        out = []
        for item in group.iter("PromotionItem"):
            price = text(item, "DiscountedPrice")
            mida = text(item, "DiscountedPricePerMida")
            out.append({
                "code": normalize_code(text(item, "ItemCode")), "type": text(item, "RewardType"),
                "qty": Decimal(text(item, "MinQty") or "0"), "price": to_agorot(price) if price else None,
                "max": Decimal(text(item, "MaxQty") or "0"), "mida": to_agorot(mida) if mida else None,
            })
        return out

    promos: dict[tuple, dict] = {}
    count = {"computed": 0, "info": 0, "coupon": 0}

    def add(promo) -> None:
        if text(promo, "AdditionalIsCoupon") == "1":
            count["coupon"] += 1
            return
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
            if r["code"] not in items or bool(items[r["code"]][2]) != weighted:
                continue
            if weighted:
                split.setdefault((None if special or free else weight_terms(r, desc, limit)) or (), []).append(r["code"])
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
            if key and weighted:
                per_kg, start, most = key
                if per_kg >= max(items[c][1] for c in codes):
                    continue
                entry["kg"] = per_kg
                entry.update({k: v for k, v in (("from", start), ("lim", most), ("min", minimum)) if v})
            elif key:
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

    bad = total = 0
    for promo in ET.fromstring(xml_bytes.decode("utf-8-sig")).iter("Promotion"):
        total += 1
        try:
            add(promo)
        except (ValueError, ArithmeticError, IndexError):
            bad += 1
    check_bad("promotions", bad, total)
    print(f"  promotions{' by weight' if weighted else ''}: {count}")
    return list(promos.values())


def download_portal(branch: dict) -> list[tuple[str, bytes]]:
    opener, token = open_session(branch["user"])
    out = []
    for kind in ("PriceFull", "PromoFull"):
        file_name = latest_file(opener, token, branch["store"], kind)
        with opener.open(BASE + "/file/d/" + urllib.parse.quote(file_name), timeout=60) as resp:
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
            raise ValueError(f"no {kind} file for store {branch['store']}")
        file_name = max(links)
        out.append((file_name, get(links[file_name])))
    return out


def published_at(file_name: str) -> str:
    stamp = re.search(r"-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)\d\d\.", file_name)
    return "{2}.{1}.{0} {3}:{4}".format(*stamp.groups()) if stamp else ""


def file_stamp(file_name: str) -> str:
    """yyyymmddhhmmss from the file name, so two files can be compared by age."""
    match = re.search(r"-(\d{8})-(\d{6})\.", file_name)
    if not match:
        raise ValueError(f"no time in the file name {file_name}")
    return match.group(1) + match.group(2)


def check_store(xml_bytes: bytes, store: str, file_name: str) -> None:
    match = re.search(r"<StoreID>\s*(\d+)\s*</StoreID>", xml_bytes[:4000].decode("utf-8-sig", "replace"), re.IGNORECASE)
    if not match or int(match.group(1)) != int(store):
        raise ValueError(f"{file_name} is not of store {store}")


def build(branch: dict, files: list[tuple[str, bytes]]) -> dict:
    """The price list of one branch, from its two downloaded files. Raises when a file is broken or too small."""
    (price_name, price_gz), (promo_name, promo_gz) = files
    price_xml, promo_xml = gzip.decompress(price_gz), gzip.decompress(promo_gz)
    check_store(price_xml, branch["store"], price_name)
    check_store(promo_xml, branch["store"], promo_name)
    items = parse_items(price_xml)
    if len(items) < MIN_ITEMS:
        raise ValueError(f"only {len(items)} items")
    promos = parse_promos(promo_xml, items)
    if len(promos) < MIN_PROMOS:
        raise ValueError(f"only {len(promos)} promotions")
    return {
        "id": branch["id"],
        "label": branch["label"],
        "sourceFile": price_name,
        "published": published_at(price_name),
        "promosFile": promo_name,
        "promosPublished": published_at(promo_name),
        "items": items,
        "promos": promos,
        "weightPromos": parse_promos(promo_xml, items, weighted=True),
    }


def download(branch: dict) -> list[tuple[str, bytes]]:
    return (download_shufersal if branch.get("source") == "shufersal" else download_portal)(branch)
