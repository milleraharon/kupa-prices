"""Run: python -m unittest"""
import unittest

import images

HEAD = b"code\turl\timage_url\timage_small_url\tname\n"
BASE = "https://images.openfoodfacts.org/images/products/"


def row(code, small):
    return f"{code}\tu\tx\t{small}\tn\n".encode("utf-8")


class Barcodes(unittest.TestCase):
    def test_only_a_real_barcode(self):
        for good in ("7290017065786", "54491472", "8000500426494", "36000291452"):
            self.assertTrue(images.real_barcode(good), good)
        # A wrong check digit, a number that a shop gave, a short one, letters.
        for bad in ("7290017065787", "2000000000008", "20000004", "200000000004", "1234", "own-1", "", "72900170657٨6"):
            self.assertFalse(images.real_barcode(bad), bad)


class Export(unittest.TestCase):
    wanted = {"7290017065786", "54491472", "36000291452"}

    def read(self, *rows):
        return images.read_export([HEAD, *rows], self.wanted, "openfoodfacts")

    def test_reads_the_file_name(self):
        got = self.read(row("7290017065786", BASE + "729/001/706/5786/front_he.12.200.jpg"),
                        row("0000054491472", BASE + "000/005/449/1472/front_en.3.200.jpg"),
                        row("0036000291452", BASE + "003/600/029/1452/front_en.44.200.jpg"),
                        row("8000500426494", BASE + "800/050/042/6494/front_en.1.200.jpg"))
        self.assertEqual(got, {"7290017065786": "front_he.12", "54491472": "front_en.3", "36000291452": "front_en.44"})

    def test_no_picture_or_a_picture_of_another_place(self):
        for bad in ("", BASE + "invalid/front_he.12.200.jpg", BASE + "729/001/706/5786/nutrition_he.12.200.jpg",
                    "https://example.com/729/001/706/5786/front_he.12.200.jpg", BASE + "729/001/706/5787/front_he.12.200.jpg"):
            self.assertEqual(self.read(row("7290017065786", bad)), {}, bad)
        self.assertEqual(self.read(b"7290017065786\tcut\n"), {})

    def test_changed_format_is_an_error(self):
        with self.assertRaises(ValueError):
            images.read_export([b"code\tname\n"], self.wanted, "openfoodfacts")


class Refresh(unittest.TestCase):
    wanted = {str(i) for i in range(100)}

    def test_failure_or_a_big_loss_keeps_the_previous(self):
        old = {**{str(i): "ffront_en.1" for i in range(50)}, "60": "bfront_en.1"}
        def broken(host, wanted):
            raise OSError("down")
        got, result = images.refresh("f", self.wanted, old, broken)
        self.assertEqual((len(got), result[:6]), (50, "failed"))
        got, result = images.refresh("f", self.wanted, old, lambda h, w: {"1": "front_en.2"})
        self.assertEqual((len(got), result[:7]), (50, "refused"))
        self.assertEqual(images.refresh("b", self.wanted, old, lambda h, w: {})[0], {"60": "bfront_en.1"})  # A small project too.
        got, result = images.refresh("f", self.wanted, old, lambda h, w: {str(i): "front_en.2" for i in range(40)})
        self.assertEqual((len(got), got["1"], result), (40, "ffront_en.2", "ok"))

    def test_products_that_are_not_sold_any_more_are_not_a_loss(self):
        old = {str(i): "ffront_en.1" for i in range(1000, 1100)} | {"1": "ffront_en.1"}
        self.assertEqual(images.refresh("f", self.wanted, old, lambda h, w: {"1": "front_en.2"}), ({"1": "ffront_en.2"}, "ok"))

    def test_food_wins_when_two_projects_have_the_barcode(self):
        items, status = images.build(self.wanted, {}, lambda h, w: {"1": "front_en.2"})
        self.assertEqual(items, {"1": "ffront_en.2"})
        self.assertEqual(status["openbeautyfacts"], {"result": "ok", "pictures": 1})


if __name__ == "__main__":
    unittest.main()
