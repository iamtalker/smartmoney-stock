import unittest

import pandas as pd

from smartmoney import overseas_backtest as bt
from smartmoney import overseas_v9 as v9
from test_overseas_v9 import company, fact


class PointInTimeTest(unittest.TestCase):
    def test_later_filings_are_hidden(self):
        gaap = {"Revenues": {"units": {"USD": [fact("2020-12-31", 1, filed="2021-02-01"),
                                              fact("2020-12-31", 2, filed="2022-02-01")]}}}
        known = bt.facts_as_of(gaap, "2021-06-30")
        self.assertEqual([i["val"] for i in known["Revenues"]["units"]["USD"]], [1])

    def test_company_history_needs_seven_filed_years(self):
        facts = company(last=2025)
        for body in facts["facts"]["us-gaap"].values():
            for items in body["units"].values():
                for item in items:  # 해마다 다음 해 2월에 제출
                    item["filed"] = f"{int(item['end'][:4]) + 1}-02-15"
        history = bt.company_history(facts, ["2022-01-31", "2023-03-31", "2026-03-31", "2028-03-31"])
        # 2016~2025 자료: 7번째(2022년치)가 나온 2023-02부터, 마지막 결산에서 460일이 지나면 끝
        self.assertEqual(sorted(history["months"]), ["2023-03-31", "2026-03-31"])


    def test_company_with_only_pretax_income_does_not_crash(self):
        facts = company(last=2025)
        gaap = facts["facts"]["us-gaap"]
        del gaap["NetIncomeLoss"]
        gaap[v9.PRETAX[0]] = gaap.pop("OperatingIncomeLoss")
        self.assertIsNotNone(bt.company_history(facts, ["2026-03-31"]))


    def test_filing_on_the_purchase_day_is_not_used(self):
        facts = company(last=2025)
        for body in facts["facts"]["us-gaap"].values():
            for items in body["units"].values():
                for item in items:
                    item["filed"] = f"{int(item['end'][:4]) + 1}-02-15"
        self.assertIsNone(bt.company_history(facts, ["2023-02-15"]))
        self.assertIsNotNone(bt.company_history(facts, ["2023-02-16"]))


class AccountingTest(unittest.TestCase):
    def test_debt_under_other_tags_is_counted(self):
        def body(value):
            return {"units": {"USD": [fact("2025-12-31", value)]}}

        gaap = {"CashAndCashEquivalentsAtCarryingValue": body(100), "LongTermDebtAndCapitalLeaseObligations": body(500),
                "DebtCurrent": body(60), "ShortTermBorrowings": body(10)}
        self.assertEqual(v9.net_cash(gaap), 100 - 560)
        gaap = {"CashAndCashEquivalentsAtCarryingValue": body(100),
                "LongTermDebt": {"units": {"USD": [fact("2024-12-31", 500)]}}}
        self.assertIsNone(v9.net_cash(gaap))  # 차입금이 있던 회사의 최신 값이 없으면 0이 아니라 모름

    def test_two_year_ends_in_one_calendar_year_are_both_kept(self):
        ends = ["2016-01-03", "2017-01-01", "2017-12-31", "2018-12-30", "2019-12-29", "2021-01-03", "2022-01-02",
                "2023-01-01", "2023-12-31"]
        flow = [fact(end, i + 1, start=f"{int(end[:4]) - 1}{end[4:]}") for i, end in enumerate(ends)]
        for item in flow:
            item["start"] = str(pd.Timestamp(item["end"]) - pd.Timedelta(days=363))[:10]
        data = v9.fundamentals({"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": flow}}}}},
                               pd.Timestamp("2024-03-01").date())
        self.assertEqual(sorted(data["years"]), list(range(2015, 2024)))
        self.assertEqual(data["years"][2023]["net_income"], 9)


class PriceTest(unittest.TestCase):
    def prices(self):
        # 2:1 분할: 분할 전 실제가 = 수정가 × 2
        index = pd.to_datetime(["2024-01-31", "2024-02-28", "2024-03-29"])
        return pd.DataFrame({"adj": [50.0, 50.0, 50.0], "amount": [1e7] * 3, "ratio": [2.0, 2.0, 1.0], "share_ratio": [2.0, 2.0, 1.0]}, index=index)

    def test_split_after_filing_scales_shares(self):
        shares = ([("2024-02-01", "2024-01-31", 100.0)], [])
        self.assertEqual(bt.shares_at(shares, self.prices(), "2024-02-28"), 100.0)
        self.assertEqual(bt.shares_at(shares, self.prices(), "2024-03-29"), 200.0)
        quote = bt.quote_at(self.prices(), shares, "2024-02-28")
        self.assertEqual((quote["price"], quote["adj"], quote["shares"]), (100.0, 50.0, 100.0))

    def test_small_dividend_drift_is_not_a_split(self):
        self.assertEqual(bt.split_factor(1.1, 1.0), 1.0)

    def test_disagreeing_share_counts_are_rejected(self):
        shares = ([("2024-02-01", "2024-01-31", 100.0)], [("2024-02-01", "2023-12-31", 1000.0)])
        self.assertIsNone(bt.shares_at(shares, self.prices(), "2024-02-28"))

    def test_future_share_count_is_hidden(self):
        shares = ([("2024-03-01", "2024-02-28", 100.0)], [])
        self.assertIsNone(bt.shares_at(shares, self.prices(), "2024-02-28"))

    def test_reported_eps_is_split_adjusted_and_must_match_share_count(self):
        data = {"eps": 8.0, "income": 200.0}
        self.assertEqual(bt.eps_at(data, 100, 4.0), 2.0)
        self.assertIsNone(bt.eps_at(data, 100, 1.0))  # 분할 반영 안 됨
        self.assertIsNone(bt.eps_at({"eps": 10.0, "income": 1000.0}, 10, 1.0))  # 주식 종류 일부만 셈
        self.assertIsNone(bt.eps_at({"eps": None, "income": 1000.0}, 100, 1.0))

    def test_ticker_pointing_to_another_company_is_detected(self):
        self.assertTrue(v9.same_company("SMITH AND WESSON BRANDS INC", "SMITH & WESSON BRANDS, INC."))
        self.assertTrue(v9.same_company("G-III APPAREL GROUP", "G III APPAREL GROUP LTD /DE/"))
        self.assertFalse(v9.same_company("Sempreon Inc", "MGP INGREDIENTS, INC."))
        self.assertTrue(v9.same_company("SMITH A O", "A. O. SMITH CORPORATION"))
        self.assertTrue(v9.same_company("BLOCK H & R INC", "H&R BLOCK, INC."))

    def test_missing_operating_income_is_filled_from_pretax_and_interest(self):
        def item(val, year, filed):
            return {"val": val, "start": f"{year}-01-01", "end": f"{year}-12-31", "filed": filed, "form": "10-K"}

        def body(*items):
            return {"units": {"USD": list(items)}}

        gaap = {"OperatingIncomeLoss": body(item(50, 2020, "2021-02-01")),
                v9.PRETAX[0]: body(item(70, 2020, "2021-02-01"), item(80, 2021, "2022-02-01")),
                "InterestExpense": body(item(5, 2021, "2022-02-01"), item(9, 2021, "2023-02-01"))}
        values = v9.annual_values(v9.fill_operating_income(gaap), ("OperatingIncomeLoss",))
        self.assertEqual(values, {"2020-12-31": 50, "2021-12-31": 85})  # 뒤에 낸 이자 정정은 미리 쓰지 않음

    def test_preferred_shares_do_not_hide_common_stock(self):
        listing = {v9._key(s): s for s in ("META", "MET/A", "BRK/B")}
        self.assertEqual(v9.listed_stocks(["META", "BRK-B"], listing), ["META", "BRK/B"])

class PriceFixTest(unittest.TestCase):
    FRAME = pd.DataFrame({"xymd": ["20170728", "20170731", "20170801", "20170802"], "clos": [1.0, 0.9, 27.0, 28.0]})
    FIX = {"종목": "NYS_X", "날짜": "20170801", "배수": 30.0, "관측비율": 30.0, "종류": "분할·병합"}

    def fixed(self, frame=None, **change):
        close, shares = bt.fix_prices("NYS_X", self.FRAME if frame is None else frame, {"NYS_X": [{**self.FIX, **change}]})
        return list(close.round(6)), list(shares.round(6))

    def test_missing_reverse_split_is_joined(self):
        self.assertEqual(self.fixed(), ([30.0, 27.0, 27.0, 28.0],) * 2)

    def test_not_applied_when_the_source_was_already_corrected(self):
        frame = self.FRAME.assign(clos=[30.0, 27.0, 27.0, 28.0])
        self.assertEqual(self.fixed(frame)[0], [30.0, 27.0, 27.0, 28.0])

    def test_spin_off_keeps_the_share_count(self):
        close, shares = self.fixed(종류="분사")
        self.assertEqual((close[0], shares[0]), (30.0, 1.0))

    def test_one_wrong_day_needs_two_lines(self):
        frame = self.FRAME.assign(clos=[30.0, 0.9, 27.0, 28.0])
        rows = [{**self.FIX, "날짜": "20170731", "배수": 1 / 30, "관측비율": 0.03}, self.FIX]
        close, _ = bt.fix_prices("NYS_X", frame, {"NYS_X": rows})
        self.assertEqual(list(close.round(6)), [30.0, 27.0, 27.0, 28.0])

    def test_other_stocks_are_untouched(self):
        self.assertEqual(list(bt.fix_prices("NYS_Y", self.FRAME, {"NYS_X": [self.FIX]})[0]), list(self.FRAME["clos"]))

    def test_table_in_the_program_is_readable(self):
        for rows in bt._fixes().values():
            for row in rows:
                self.assertGreater(float(row["배수"]), 0)
                self.assertGreater(float(row["관측비율"]), 0)
                self.assertRegex(row["날짜"], r"^\d{8}$")
                self.assertIn(row["종류"], ("분할·병합", "값 오류", "분사", "재상장"))


class SameStockTest(unittest.TestCase):
    FRAME = pd.DataFrame({"xymd": ["20160411", "20160412", "20160601", "20170404", "20170405"],
                          "clos": [2.0, 1.0, 1.0, 23.0, 24.0], "tvol": [5, 5, 0, 5, 5]})

    def test_history_before_a_long_stop_is_another_stock(self):  # 멈춘 동안 채워진 거래량 0인 날도 뺀다
        self.assertEqual(list(bt.same_stock("NYS_X", self.FRAME, {})["xymd"]), ["20170404", "20170405"])

    def test_ordinary_history_is_kept(self):
        frame = self.FRAME.assign(xymd=["20160411", "20160412", "20160413", "20160414", "20160523"])
        self.assertEqual(len(bt.same_stock("NYS_X", frame, {})), 5)

    def test_new_stock_without_a_stop(self):
        fix = {"NYS_X": [{"날짜": "20170405", "종류": "재상장"}]}
        self.assertEqual(list(bt.same_stock("NYS_X", self.FRAME, fix)["xymd"]), ["20170405"])


class ShareChangeTest(unittest.TestCase):
    PRICES = pd.DataFrame({"share_ratio": [2.4, 2.4, 1.0, 1.0]},
                          index=pd.to_datetime(["2015-04-20", "2015-06-30", "2015-07-31", "2015-10-20"]))

    def change(self, after):
        rows = [("2015-04-20", "2015-04-15", 100.0), ("2015-10-20", "2015-10-15", after)]
        return bt.share_change((rows, []), self.PRICES, "2015-04-20", "2015-07-31")

    def test_spin_off_is_not_a_share_split(self):
        self.assertEqual(self.change(98.0), 1.0)

    def test_real_split_is_kept(self):
        self.assertAlmostEqual(self.change(235.0), 2.4)

    def test_price_ratio_is_used_without_a_later_filing(self):
        self.assertAlmostEqual(bt.share_change(([("2015-04-20", "2015-04-15", 100.0)], []), self.PRICES,
                                               "2015-04-20", "2015-07-31"), 2.4)


class RateTest(unittest.TestCase):
    def test_rate_of_that_month(self):
        self.assertAlmostEqual(bt.rate_at("2014-01-31"), 1080.36, places=2)
        self.assertEqual(bt.rate_at("2030-01-31"), bt.rate_at("2026-11-30"))
        with self.assertRaises(ValueError):
            bt.rate_at("2000-01-31")


if __name__ == "__main__":
    unittest.main()
