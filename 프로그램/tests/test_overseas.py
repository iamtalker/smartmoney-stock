import csv
import gzip
import tempfile
import unittest
from pathlib import Path

from smartmoney import overseas


class OverseasTest(unittest.TestCase):
    def test_master_keeps_stocks_only(self):
        stock = "US\t22\tNAS\t나스닥\tAAPL\tNASAAPL\t애플\tAPPLE\t2\tUSD\t4"
        etf = "US\t22\tNAS\t나스닥\tQQQ\tNASQQQ\t큐\tQQQ\t3\tUSD\t4"
        self.assertEqual([r["symbol"] for r in overseas.parse_master(stock + "\n" + etf)], ["AAPL"])

    def test_history_pages_back_and_cuts_at_start(self):
        pages = {"": ["20200106", "20200103"], "20200102": ["20200102", "20191231"]}
        asked = []

        def fetch(base):
            asked.append(base)
            return [{"xymd": day} for day in pages.get(base, [])]

        rows = overseas.history(fetch, start="20200101")
        self.assertEqual([r["xymd"] for r in rows], ["20200102", "20200103", "20200106"])
        self.assertEqual(asked, ["", "20200102"])

    def test_history_stops_when_nothing_new(self):
        rows = overseas.history(lambda base: [{"xymd": "20200106"}], start="20080101")
        self.assertEqual(len(rows), 1)

    def test_save_and_safe_file_name(self):
        with tempfile.TemporaryDirectory() as temp:
            path = overseas.price_path(Path(temp), "NYS", "BRK/B")
            self.assertEqual(path.name, "NYS_BRK-B.csv.gz")
            overseas.save_prices(path, [{"xymd": "20200102", "clos": "1.5", "extra": "x"}])
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                self.assertEqual(next(csv.DictReader(handle))["clos"], "1.5")


if __name__ == "__main__":
    unittest.main()
