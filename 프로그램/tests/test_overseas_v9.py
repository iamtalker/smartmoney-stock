import unittest
from datetime import date

import pandas as pd

from smartmoney import overseas_v9 as v9


def fact(end, val, form="10-K", start=None, filed=None):
    item = {"end": end, "val": val, "form": form, "filed": filed or end}
    return {**item, "start": start} if start else item


def gaap(**tags):
    return {tag: {"units": {"USD": items}} for tag, items in tags.items()}


def company(income=100.0, last=2025):
    """해마다 같은 우량 회사 10년치."""
    years = range(last - 9, last + 1)
    flow = lambda value: [fact(f"{y}-12-31", value, start=f"{y}-01-01") for y in years]
    stock = lambda value: [fact(f"{y}-12-31", value) for y in years]
    data = gaap(NetIncomeLoss=flow(income), OperatingIncomeLoss=flow(150.0), Revenues=flow(1000.0),
                NetCashProvidedByUsedInOperatingActivities=flow(130.0),
                PaymentsToAcquirePropertyPlantAndEquipment=flow(30.0), StockholdersEquity=stock(500.0),
                Assets=stock(800.0), CashAndCashEquivalentsAtCarryingValue=stock(200.0), LongTermDebt=stock(50.0))
    data["EarningsPerShareBasic"] = {"units": {"USD/shares": flow(1.0)}}
    return {"facts": {"us-gaap": data}}


class StatementTest(unittest.TestCase):
    def test_trailing_twelve_months(self):
        data = gaap(Revenues=[
            fact("2025-12-31", 100, start="2025-01-01"),
            fact("2025-06-30", 40, "10-Q", "2025-01-01"),
            fact("2026-06-30", 55, "10-Q", "2026-01-01"),
            fact("2026-06-30", 30, "10-Q", "2026-04-01"),
        ])
        self.assertEqual(v9.trailing(data, ("Revenues",)), 115)

    def test_annual_takes_restated_value_and_fills_missing_year_from_next_tag(self):
        data = gaap(Revenues=[fact("2025-12-31", 1, start="2025-01-01", filed="2026-02-01"),
                              fact("2025-12-31", 2, "10-K/A", "2025-01-01", "2026-05-01")],
                    SalesRevenueNet=[fact("2024-12-31", 9, start="2024-01-01")])
        self.assertEqual(v9.annual_values(data, ("Revenues", "SalesRevenueNet")), {"2025-12-31": 2, "2024-12-31": 9})

    def test_fundamentals_pass_and_stale_or_short_history_rejected(self):
        data = v9.fundamentals(company(), date(2026, 6, 1))
        self.assertEqual((data["roe"], data["net_cash"], data["debt_ratio"]), (20.0, 150.0, 60.0))
        self.assertEqual(data["assets"], 800.0)
        self.assertTrue(v9.screen_statements(data))
        self.assertIsNone(v9.fundamentals(company(last=2022), date(2026, 6, 1)))

    def test_income_falls_back_to_profit_loss_less_minority_share(self):
        # 폭스처럼 10-K에는 ProfitLoss만 있고 NetIncomeLoss는 주총 서류에만 있는 회사
        facts = company()
        data = facts["facts"]["us-gaap"]
        yearly = data.pop("NetIncomeLoss")["units"]["USD"]
        data["ProfitLoss"] = {"units": {"USD": yearly}}
        data["NetIncomeLoss"] = {"units": {"USD": [{**i, "form": "DEF 14A"} for i in yearly]}}
        data["NetIncomeLossAttributableToNoncontrollingInterest"] = {
            "units": {"USD": [{**i, "val": 10.0} for i in yearly]}}
        found = v9.fundamentals(facts, date(2026, 6, 1))
        self.assertEqual((found["income"], found["roe"], found["parent_share"]), (90.0, 18.0, 0.9))

    def test_income_ignores_item_the_company_stopped_reporting(self):
        # 에코랩·캐터필러처럼 연간 NetIncomeLoss를 끊은 회사: 옛 연간 값을 최신으로 읽으면 안 된다
        facts = company()
        data = facts["facts"]["us-gaap"]
        yearly = data["NetIncomeLoss"]["units"]["USD"]
        data["ProfitLoss"] = {"units": {"USD": yearly}}
        data["NetIncomeLoss"] = {"units": {"USD": [{**i, "val": 40.0} for i in yearly if i["end"] < "2019"]}}
        self.assertEqual(v9.fundamentals(facts, date(2026, 6, 1))["income"], 100.0)
        # 롤린스처럼 보통주 귀속 순이익으로만 내면 그 값을 먼저 쓴다
        data["NetIncomeLossAvailableToCommonStockholdersBasic"] = {"units": {"USD": [{**i, "val": 95.0} for i in yearly]}}
        found = v9.fundamentals(facts, date(2026, 6, 1))
        self.assertEqual((found["income"], found["parent_share"]), (95.0, 0.95))
        # EPS도 끊겼으면 옛 값 대신 모름
        eps = data["EarningsPerShareBasic"]["units"]["USD/shares"]
        data["EarningsPerShareBasic"] = {"units": {"USD/shares": [i for i in eps if i["end"] < "2019"]}}
        self.assertIsNone(v9.fundamentals(facts, date(2026, 6, 1))["eps"])
        # 몬스터처럼 계속영업 EPS로 바꿔 냈으면 그 값
        data["IncomeLossFromContinuingOperationsPerBasicShare"] = {"units": {"USD/shares": [{**i, "val": 0.9} for i in eps]}}
        self.assertEqual(v9.fundamentals(facts, date(2026, 6, 1))["eps"], 0.9)

    def test_appraise_converts_to_won_and_applies_floors(self):
        data = v9.fundamentals(self.scaled(1e6), date(2026, 6, 1))
        quote = {"price": 5.0, "shares": 100e6, "rate": 1000.0, "trading_value": 1e9}
        row = v9.appraise(data, quote, "3560")
        self.assertEqual(row["현재종가(원)"], 5000)
        self.assertEqual(row["시가총액(원)"], 5e11)
        self.assertEqual(row["PER(배)"], 5.0)
        self.assertGreaterEqual(row["1차 매도가(원)"], row["목표주가(원)"])
        self.assertIsNone(v9.appraise(data, {**quote, "trading_value": 4e8}, "3560"))
        self.assertIsNone(v9.appraise(data, quote, "6021"))  # 금융업
        self.assertIsNone(v9.appraise(data, {**quote, "price": 500.0}, "3560"))  # 비쌈

    @staticmethod
    def scaled(factor):
        facts = company()
        for tag, body in facts["facts"]["us-gaap"].items():
            if "USD" in body["units"]:
                for item in body["units"]["USD"]:
                    item["val"] *= factor
        return facts

    def test_industry_and_foreign(self):
        self.assertEqual(v9.industry_group("7372"), (False, "기술·게임"))
        self.assertEqual(v9.industry_group("6798"), (False, "정책"))
        self.assertEqual(v9.industry_group("6331"), (True, ""))
        self.assertTrue(v9.is_foreign({"stateOfIncorporation": "E9"}))
        self.assertFalse(v9.is_foreign({"stateOfIncorporation": "DE", "addresses": {"business": {"stateOrCountry": "CA"}}}))


def row(code, per, roe, cv=0.1, group=""):
    return {"종목코드": code, "종목명": code, "PER(배)": per, "ROE(%)": roe, "영업이익 변동계수": cv, "외부 영향 업종": group,
            "현재종가(원)": 1000.0, "목표주가(원)": 1500.0, "1차 매도가(원)": 2000.0, "2차 매도가(원)": 3000.0}


class CombineTest(unittest.TestCase):
    def test_both_countries_ranked_together(self):
        korea = pd.DataFrame([row("000001", 5, 10), row("000002", 9, 8)])
        usa = pd.DataFrame([{**row("AAA", 3, 30), "국가": "미국", "환율": 1000.0},
                            {**row("BBB", 4, 40, cv=9.0, group="기술·게임"), "국가": "미국", "환율": 1000.0}])
        table = v9.combine(korea, usa, tags={})
        self.assertEqual(table["종목코드"].tolist(), ["AAA", "000001", "000002", "BBB"])
        self.assertEqual(table["현재종가(현지)"].tolist(), [1.0, 1000.0, 1000.0, 1.0])

    def test_korea_only_keeps_order(self):
        korea = pd.DataFrame([{**row("000001", 4, 20), "순위": 1}, {**row("000002", 5, 10), "순위": 2}])
        self.assertEqual(v9.combine(korea, None, tags={})["종목코드"].tolist(), ["000001", "000002"])


if __name__ == "__main__":
    unittest.main()
