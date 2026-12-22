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
        return pd.DataFrame({"adj": [50.0, 50.0, 50.0], "amount": [1e7] * 3, "ratio": [2.0, 2.0, 1.0]}, index=index)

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

if __name__ == "__main__":
    unittest.main()
