import unittest

import pandas as pd

from smartmoney.portfolio_rotation import portfolio_rotation


class PortfolioRotationTests(unittest.TestCase):
    def setUp(self):
        self.calendar = pd.bdate_range("2020-01-02", periods=700)
        index = pd.Series(range(len(self.calendar)), index=self.calendar, dtype="float64") + 100.0
        self.indexes = {"코스피": index}

    def make_picks(self, days, rows):
        data = []
        for day_index, items in enumerate(rows):
            for code in items:
                # Match the source CSV: ranking is represented by row order.
                data.append({"기준일": days[day_index], "종목코드": code,
                             "기준가(원)": 100.0, "매도1": 1000.0, "매도2": 2000.0})
        return pd.DataFrame(data, columns=["기준일", "종목코드", "기준가(원)", "매도1", "매도2"])

    def make_cache(self, codes, prices=None):
        prices = prices or {}
        return {code: ([(d.date().isoformat(), prices.get(code, 100.0)) for d in self.calendar], [])
                for code in codes}

    def days(self, count):
        return [d.date().isoformat() for d in self.calendar[:count]]

    def test_file_order_selects_next_rank_after_held_recommendation(self):
        days = self.days(2)
        picks = self.make_picks(days, [["000001"], ["000001", "000002"]])
        result = portfolio_rotation(days, picks, self.indexes,
                                    self.make_cache(["000001", "000002"]), days[0], 1)
        buys = result["매수 기록"]
        self.assertEqual([b["종목코드"] for b in buys], ["000001", "000002"])
        self.assertGreaterEqual(result["보유중_건너뜀_횟수"], 1)

    def test_previous_list_fills_empty_date_and_r0_does_not(self):
        days = self.days(2)
        picks = self.make_picks(days, [["000001", "000002"], []])
        cache = self.make_cache(["000001", "000002"])
        result = portfolio_rotation(days, picks, self.indexes, cache, days[0], 1, fill_previous=True)
        result_r0 = portfolio_rotation(days, picks, self.indexes, cache, days[0], 1, fill_previous=False)
        self.assertTrue(any(b["기준일"] == days[1] and b["종목코드"] == "000002"
                            for b in result["이전목록_채움_매수"]))
        self.assertEqual(result["이전목록_채움_횟수"], 1)
        self.assertEqual(result_r0["이전목록_채움_횟수"], 0)
        self.assertFalse(any(b["기준일"] == days[1] for b in result_r0["매수 기록"]))

    def test_sale_occurs_on_first_session_after_365_calendar_days(self):
        days = self.days(1)
        picks = self.make_picks(days, [["000001"]])
        result = portfolio_rotation(days, picks, self.indexes, self.make_cache(["000001"]), days[0], 1)
        expected = self.calendar[self.calendar >= self.calendar[0] + pd.Timedelta(days=365)][0].date().isoformat()
        sale = result["매도 기록"][0]
        self.assertEqual(sale["매도일"], expected)
        self.assertGreaterEqual(sale["보유일수"], 365)

    def test_lump_sum_ladder_carries_empty_month_allocation(self):
        days = self.days(3)
        picks = self.make_picks(days, [["000001"], [], ["000002"]])
        result = portfolio_rotation(days, picks, self.indexes,
                                    self.make_cache(["000001", "000002"]), days[0], 1)
        buys = {b["기준일"]: b for b in result["매수 기록"]}
        self.assertAlmostEqual(buys[days[0]]["매수금액"], 1 / 12)
        self.assertAlmostEqual(buys[days[2]]["매수금액"], 2 / 12)

    def test_lump_sum_reserve_keeps_nav_and_mdd_near_one_at_constant_prices(self):
        days = self.days(12)
        codes = [f"{i:06d}" for i in range(1, 13)]
        picks = self.make_picks(days, [[code] for code in codes])
        result = portfolio_rotation(days, picks, self.indexes,
                                    self.make_cache(codes), days[0], 1)

        self.assertTrue(all(abs(value - 1.0) < 0.01 for value in result["nav"]))
        self.assertGreaterEqual(result["MDD%"], -1.0)
        self.assertEqual(len(result["매수 기록"]), 12)
        for buy in result["매수 기록"]:
            self.assertAlmostEqual(buy["매수금액"], 1 / 12)

    def test_buy_and_sell_costs_reduce_constant_price_value(self):
        days = self.days(1)
        picks = self.make_picks(days, [["000001"]])
        result = portfolio_rotation(days, picks, self.indexes, self.make_cache(["000001"]), days[0], 1)
        sale = result["매도 기록"][0]
        expected = (1 / 12) * (1 - 0.0025) * (1 - 0.0025)
        self.assertAlmostEqual(sale["매도금액(비용후)"], expected)
        self.assertAlmostEqual(sale["수익률%"], 0.0)


if __name__ == "__main__":
    unittest.main()
