"""Daily price history, to tell later whether a promotion is really cheaper than before.

One file per branch: {"since": yyyymmdd, "items": {code: [[yyyymmdd, price, promo], ...]}}. Money is in agorot.
promo is the price per unit in the best simple promotion of that day, or 0. A row is added only when something changed.
A price of 0 means that the product left the list on that day.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

KEEP_DAYS = 400


def israel_now() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Jerusalem"))
    except Exception:  # Windows without the time zone data.
        return datetime.now(timezone(timedelta(hours=2)))


def promo_prices(data: dict, now: str) -> dict[str, int]:
    """Best price per unit of each product. Without conditions, coupons and minimum purchases."""
    best: dict[str, int] = {}
    for promo in data["promos"]:
        if promo.get("info") or promo.get("min") or not promo["s"] <= now <= promo["e"]:
            continue
        for code in promo["items"]:
            price = data["items"][code][1]
            free = promo.get("free", 0)
            unit = round(price * (promo["q"] - free) / promo["q"]) if free else round(promo["p"] / promo["q"])
            if unit < price:
                best[code] = min(unit, best.get(code, unit))
    return best


def update(old: dict | None, data: dict, when: datetime) -> dict:
    """The history with the prices of today. The last state of each day is kept."""
    today = int(when.strftime("%Y%m%d"))
    oldest = int((when - timedelta(days=KEEP_DAYS)).strftime("%Y%m%d"))
    promos = promo_prices(data, when.strftime("%Y-%m-%dT%H:%M"))
    items = {code: [list(row) for row in rows] for code, rows in (old or {}).get("items", {}).items()}
    for code, (_, price, weighted, *_size) in data["items"].items():
        if weighted:
            continue
        rows = items.setdefault(code, [])
        if rows and rows[-1][0] == today:
            rows.pop()
        state = [price, promos.get(code, 0)]
        if not rows or rows[-1][1:] != state:
            rows.append([today, *state])
        # Rows from before the limit go, except the last of them: it was still the price when the limit passed.
        while len(rows) > 1 and rows[1][0] <= oldest:
            rows.pop(0)
    for code in list(items.keys() - data["items"].keys()):
        rows = items[code]
        if rows[-1][1]:
            if rows[-1][0] == today:
                rows.pop()
            rows.append([today, 0, 0])
        elif rows[-1][0] <= oldest:
            del items[code]
    return {"since": (old or {}).get("since", today), "items": items}
