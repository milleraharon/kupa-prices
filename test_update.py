"""Run: python -m unittest"""
import gzip
import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import fetch_prices as fp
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


if __name__ == "__main__":
    unittest.main()
