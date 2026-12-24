"""Run: python -m unittest"""
import gzip
import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import fetch_prices as fp
import history
import update

update.RETRY_SECONDS = 0
BRANCH = {"id": "shop-007", "store": "007", "label": "shop"}


def files(day="20261223", hour="120000", store="007", products=1200, price=5.0, promos=120, raised=0):
    items = "".join(
        f"<Item><ItemCode>{1000 + i}</ItemCode><ItemName>p{i}</ItemName><ItemPrice>{price + (1 if i < raised else 0)}</ItemPrice>"
        f"<bIsWeighted>0</bIsWeighted></Item>" for i in range(products))
    deals = "".join(
        f"<Promotion><PromotionDescription>d{i}</PromotionDescription><PromotionStartDateTime>2026-12-01T00:00:00.000</PromotionStartDateTime>"
        f"<PromotionEndDateTime>2027-01-02T23:59:00.000</PromotionEndDateTime><ClubID>0</ClubID><AdditionalIsCoupon>0</AdditionalIsCoupon>"
        f"<Groups><Group><MinPurchaseAmount>0.00</MinPurchaseAmount><PromotionItems><PromotionItem><ItemCode>{1000 + i}</ItemCode>"
        f"<RewardType>10</RewardType><MinQty>2</MinQty><DiscountedPrice>8.00</DiscountedPrice></PromotionItem></PromotionItems></Group></Groups></Promotion>"
        for i in range(promos))
    pack = lambda body: gzip.compress(f"<Root><StoreID>{store}</StoreID>{body}</Root>".encode("utf-8"))
    return [(f"PriceFull1-001-{store}-{day}-{hour}.gz", pack(f"<Items>{items}</Items>")),
            (f"PromoFull1-001-{store}-{day}-{hour}.gz", pack(f"<Promotions>{deals}</Promotions>"))]


class Refresh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.prev, self.out = Path(self.tmp.name, "prev"), Path(self.tmp.name, "out")
        self.prev.mkdir(); self.out.mkdir()
        self.old = fp.build(BRANCH, files())
        (self.prev / "shop-007.json").write_text(json.dumps(self.old), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_with(self, source, accept=False):
        download = source if callable(source) else lambda branch: source
        res = update.refresh(BRANCH, self.prev, self.out, accept, download)
        return res["result"], json.loads((self.out / "shop-007.json").read_text(encoding="utf-8")), res

    def assertKept(self, source, result="failed"):
        got, data, _ = self.run_with(source)
        self.assertEqual(got, result)
        self.assertEqual(data, self.old)

    def test_newer_files_replace_the_list(self):
        got, data, res = self.run_with(files(hour="180000", raised=50))
        self.assertEqual(got, "updated")
        self.assertEqual(data["published"], "23.12.2026 18:00")
        self.assertEqual(data["items"]["1000"][1], 600)
        self.assertEqual(res["published"], "23.12.2026 18:00")

    def test_the_same_files_change_nothing(self):
        self.assertKept(files(), "unchanged")

    def test_a_site_that_is_down_keeps_the_list(self):
        def down(branch):
            raise OSError("timed out")
        self.assertKept(down)

    def test_a_second_try_is_enough(self):
        calls = []
        def flaky(branch):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("reset")
            return files(hour="180000")
        self.assertEqual(self.run_with(flaky)[0], "updated")

    def test_empty_cut_or_small_files_keep_the_list(self):
        good = files(hour="180000")
        self.assertKept([(good[0][0], b""), good[1]])
        self.assertKept([(good[0][0], good[0][1][:500]), good[1]])
        self.assertKept(files(hour="180000", products=900))
        self.assertKept(files(hour="180000", promos=20))

    def test_a_file_of_another_store_keeps_the_list(self):
        self.assertKept(files(hour="180000", store="008"))

    def test_an_older_file_keeps_the_list(self):
        self.assertKept(files(day="20261222"), "refused")

    def test_a_big_drop_or_a_big_change_needs_a_person(self):
        big = files(hour="180000", products=3000)
        (self.prev / "shop-007.json").write_text(json.dumps(fp.build(BRANCH, big)), encoding="utf-8")
        self.assertEqual(self.run_with(files(hour="190000", products=2000))[0], "refused")
        self.assertEqual(self.run_with(files(hour="190000", products=2000), accept=True)[0], "updated")
        self.assertEqual(self.run_with(files(hour="190000", products=3000, raised=1000))[0], "refused")
        self.assertEqual(self.run_with(files(hour="190000", products=3000, raised=800))[0], "updated")

    def test_accept_lets_an_older_file_in(self):
        self.assertEqual(self.run_with(files(day="20261222"), accept=True)[0], "updated")

    def test_a_future_date_is_refused_even_on_the_first_run(self):
        far = files(day=(datetime.now() + timedelta(days=5)).strftime("%Y%m%d"))
        self.assertKept(far, "refused")
        (self.prev / "shop-007.json").unlink()
        (self.out / "shop-007.json").unlink()
        self.assertEqual(update.refresh(BRANCH, self.prev, self.out, False, lambda b: far)["result"], "refused")

    def test_a_site_that_drips_is_given_up(self):
        saved, update.DOWNLOAD_SECONDS = update.DOWNLOAD_SECONDS, 0.1
        try:
            start = time.monotonic()
            self.assertKept(lambda branch: time.sleep(3))
            self.assertLess(time.monotonic() - start, 2)
        finally:
            update.DOWNLOAD_SECONDS = saved

    def broken(self, price_rows=0, promo_rows=0):
        good = files(hour="180000")
        price, promo = (gzip.decompress(body).decode("utf-8") for _, body in good)
        price = price.replace("<ItemPrice>5.0<", "<ItemPrice>N/A<", price_rows)
        promo = promo.replace("<PromotionEndDateTime>2027-01-02T23:59:00.000<", "<PromotionEndDateTime><", promo_rows)
        return [(good[0][0], gzip.compress(price.encode("utf-8"))), (good[1][0], gzip.compress(promo.encode("utf-8")))]

    def test_one_broken_row_is_skipped_and_many_refuse_the_file(self):
        got, data, _ = self.run_with(self.broken(price_rows=1, promo_rows=1))
        self.assertEqual((got, len(data["items"]), len(data["promos"])), ("updated", 1199, 119))  # Both broken rows are of product 1000.
        self.assertKept(self.broken(price_rows=100))
        self.assertKept(self.broken(promo_rows=10))

    def test_a_zero_price_is_not_a_product(self):
        good = files(hour="180000")
        free = gzip.decompress(good[0][1]).replace(b"<ItemPrice>5.0<", b"<ItemPrice>0.00<", 1)
        self.assertNotIn("1000", self.run_with([(good[0][0], gzip.compress(free)), good[1]])[1]["items"])

    def test_the_first_run_has_no_previous_list(self):
        (self.prev / "shop-007.json").unlink()
        self.assertEqual(self.run_with(files())[0], "updated")


class Size(unittest.TestCase):
    def test_sizes_as_the_chains_write_them(self):
        for quantity, measure, want in (
            ("350.00", "100 גרם", [350, "g"]), ("1.75", 'ק"ג', [1750, "g"]), ("1.00", "1קילוגרם", [1000, "g"]),
            ("750.00", '100 מ"ל', [750, "m"]), ("1.50", "1ליטר", [1500, "m"]), ("290.00", "100 מיליליטר", [290, "m"]),
            ("12.00", "יחידה", [12, "u"]), ("1.00", "יחידות", []), ("30.00", "מטרים", [30, "t"]),
            ("1.00", "100 גרם", []), ("0.00", "ליטר", []), ("", "100 גרם", []), ("N/A", "100 גרם", []), ("NaN", "100 גרם", []), ("5.00", "לא ידוע", []),
        ):
            self.assertEqual(fp.package_size(quantity, measure), want, (quantity, measure))



def weight_promo(desc="עגבניה ב6.9 מוגבל ל3", price="6.90", mida="6.900", qty="0.010", top="3", limit="3", minimum="0.00", kind="3", extra="", code="7290000000017"):
    return (f"<Promotion><PromotionDescription>{desc}</PromotionDescription><PromotionStartDateTime>2026-12-01T00:00:00.000</PromotionStartDateTime>"
            f"<PromotionEndDateTime>2027-01-02T23:59:00.000</PromotionEndDateTime><RedemptionLimit>{limit}</RedemptionLimit><ClubID>0</ClubID>"
            f"<AdditionalIsCoupon>0</AdditionalIsCoupon>{extra}<Groups><Group><MinPurchaseAmount>{minimum}</MinPurchaseAmount><PromotionItems>"
            f"<PromotionItem><ItemCode>{code}</ItemCode><RewardType>{kind}</RewardType><MinQty>{qty}</MinQty><MaxQty>{top}</MaxQty>"
            f"<DiscountedPrice>{price}</DiscountedPrice><DiscountedPricePerMida>{mida}</DiscountedPricePerMida></PromotionItem>"
            f"</PromotionItems></Group></Groups></Promotion>")


class WeightPromotions(unittest.TestCase):
    ITEMS = {"7290000000017": ["עגבניה", 990, 1], "7290000000024": ["במבה", 690, 0]}

    def terms(self, weighted=True, **kw):
        found = fp.parse_promos(f"<Root>{weight_promo(**kw)}</Root>".encode("utf-8"), self.ITEMS, weighted)
        self.assertLessEqual(len(found), 1)
        return {k: v for k, v in found[0].items() if k not in ("d", "s", "e", "items")} if found else None

    def test_a_price_for_a_kilogram_with_a_limit(self):
        self.assertEqual(self.terms(), {"kg": 690, "lim": 3000})
        self.assertEqual(self.terms(desc="עוף ב6.90 מעל 75 מו3", minimum="75.00"), {"kg": 690, "lim": 3000, "min": 7500})
        self.assertEqual(self.terms(desc="עוף ב6.90 מעל75 מ", minimum="75.00"), {"kg": 690, "lim": 3000, "min": 7500})
        self.assertEqual(self.terms(desc="עגבניה 6.90", top="", limit=""), {"kg": 690})

    def test_a_chain_that_writes_the_limit_in_other_units(self):
        self.assertEqual(self.terms(desc="עגבניה 6.9 מוגבל 3 ק ג", top="30", limit="30"), {"kg": 690, "lim": 3000})
        self.assertEqual(self.terms(desc="עגבניה 6.90 מוג 4", top="", limit="4000"), {"kg": 690, "lim": 4000})

    def test_a_price_from_a_minimum_weight(self):
        self.assertEqual(self.terms(desc="חזה עוף 2 ב 15", qty="1.850", price="13.88", mida="7.500", top="", limit=""), {"kg": 750, "from": 1850})

    def test_what_is_not_clear_is_shown_and_not_computed(self):
        for kw in ({"desc": "עגבניה 6.9 מוגבל 5"}, {"desc": "עגבניה 6.9", "top": "30", "limit": "30"}, {"mida": "9.000"}, {"mida": ""}, {"price": ""},
                   {"kind": "0"}, {"extra": "<AdditionalRestrictions>1</AdditionalRestrictions>"}, {"desc": "עגבניה 6.9 מועדון"},
                   {"desc": "עגבניה קניה מעל100"}, {"qty": "0"}):
            self.assertEqual(self.terms(**kw), {"info": 1}, kw)

    def test_a_promotion_that_does_not_save_is_left_out(self):
        self.assertIsNone(self.terms(price="9.90", mida="9.900"))

    def test_the_two_kinds_never_mix(self):
        self.assertIsNone(self.terms(weighted=False))
        self.assertIsNone(self.terms(code="7290000000024"))
        self.assertEqual(fp.build(BRANCH, files())["weightPromos"], [])


class History(unittest.TestCase):
    def data(self, price=500, p=800, items=("1000",), **over):
        promo = {"d": "", "s": "2026-12-01T00:00", "e": "2027-01-02T23:59", "q": 2, "p": p, "items": list(items), **over}
        return {"items": {"1000": ["a", price, 0], "2000": ["b", 900, 0], "3000": ["w", 100, 1, 500, "g"]}, "promos": [promo]}

    def day(self, text):
        return datetime.strptime(text, "%Y-%m-%d %H:%M")

    def test_a_row_is_added_only_when_something_changed(self):
        h = history.update(None, self.data(), self.day("2026-12-23 09:00"))
        self.assertEqual(h, {"since": 20261223, "items": {"1000": [[20261223, 500, 400]], "2000": [[20261223, 900, 0]]}})
        self.assertEqual(history.update(h, self.data(), self.day("2026-12-24 09:00")), h)
        h = history.update(h, self.data(price=600), self.day("2026-12-25 09:00"))
        self.assertEqual(h["items"]["1000"], [[20261223, 500, 400], [20261225, 600, 400]])
        h = history.update(h, self.data(price=600), self.day("2027-01-03 09:00"))  # The promotion ended.
        self.assertEqual(h["items"]["1000"][-1], [20270103, 600, 0])

    def test_the_last_state_of_the_day_is_kept(self):
        h = history.update(None, self.data(), self.day("2026-12-23 09:00"))
        h = history.update(h, self.data(price=600), self.day("2026-12-24 09:00"))
        self.assertEqual(history.update(h, self.data(), self.day("2026-12-24 18:00"))["items"]["1000"], [[20261223, 500, 400]])

    def test_only_simple_promotions_that_save(self):
        now = "2026-12-23T09:00"
        self.assertEqual(history.promo_prices(self.data(free=1, p=0), now), {"1000": 250})
        for data in (self.data(info=1), self.data(min=7500), self.data(p=1000), self.data(s="2026-12-24T00:00")):
            self.assertEqual(history.promo_prices(data, now), {})

    def test_old_rows_go_but_the_price_at_the_limit_stays(self):
        h = {"since": 20250101, "items": {"1000": [[20250101, 100, 0], [20250201, 200, 0], [20261001, 500, 400]]}}
        got = history.update(h, self.data(), self.day("2026-12-23 09:00"))
        self.assertEqual(got["items"]["1000"], [[20250201, 200, 0], [20261001, 500, 400]])

    def test_a_product_that_left_the_list_is_marked_and_later_removed(self):
        h = history.update({"since": 1, "items": {"9": [[20261001, 1, 0]]}}, self.data(), self.day("2026-12-23 09:00"))
        self.assertEqual(h["items"]["9"], [[20261001, 1, 0], [20261223, 0, 0]])
        self.assertEqual(history.update(h, self.data(), self.day("2026-12-24 09:00"))["items"]["9"], h["items"]["9"])
        self.assertNotIn("9", history.update(h, self.data(), self.day("2028-03-01 09:00"))["items"])

    def test_a_failed_or_damaged_run_never_loses_the_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            prev, out = Path(tmp, "prev"), Path(tmp, "out")
            (prev / "history").mkdir(parents=True); out.mkdir()
            (prev / "history/x.json").write_text('{"since":1,"items":{}}', encoding="utf-8")
            read = lambda: (out / "history/x.json").read_text(encoding="utf-8")
            self.assertEqual(update.keep_history("x", "failed", prev, out), "")
            self.assertEqual(read(), '{"since":1,"items":{}}')
            self.assertIn("history:", update.keep_history("x", "updated", prev, out))  # No price list to read.
            self.assertEqual(read(), '{"since":1,"items":{}}')
            (out / "x.json").write_text(json.dumps(self.data()), encoding="utf-8")
            self.assertEqual(update.keep_history("x", "updated", prev, out), "")
            self.assertEqual(len(json.loads(read())["items"]), 2)
            (prev / "history/x.json").write_text("{cut", encoding="utf-8")
            self.assertIn("history:", update.keep_history("x", "updated", prev, out))
            self.assertEqual(read(), "{cut")


if __name__ == "__main__":
    unittest.main()
