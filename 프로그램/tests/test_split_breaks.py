"""분할·병합이 있는 종목을 과거 채점에서 빼지 않고 비율로 맞춰 센다."""
import unittest
from datetime import date
from unittest import mock

import numpy as np
import pandas as pd

from smartmoney import bear_score as bs
from smartmoney import strategy as S
from smartmoney import strategy_random as R
from smartmoney.analysis import price

# 2026-01-05에 1주가 3주가 됨(가격 1/3)
HISTORY = {"columns": ["date", "close", "volume"],
           "rows": [["20260102", 30000, 100], ["20260105", 10000, 300], ["20260106", 12000, 300]],
           "breaks": [{"date": "20260105", "price_ratio": 0.339, "simple": "1/3"}]}


class SplitBreakTest(unittest.TestCase):
    def test_share_factor(self):
        days = price.break_days(HISTORY)
        self.assertAlmostEqual(price.share_factor(days, date(2026, 1, 2)), 1 / 3)
        self.assertEqual(price.share_factor(days, date(2026, 1, 5)), 1.0)
        unknown = price.break_days({"breaks": ["20260105"]})
        self.assertIsNone(price.share_factor(unknown, date(2026, 1, 2)))

    def test_history_before_split_is_kept_with_share_factor(self):
        S._RAW_HISTORY.pop("999999", None)
        with mock.patch.object(price, "_get_json", return_value=HISTORY):
            found = S.history_loader()("999999", date(2026, 1, 2))
        S._RAW_HISTORY.pop("999999", None)
        self.assertEqual(list(found.close), [30000])
        self.assertAlmostEqual(found.share_factor, 1 / 3)

    def test_share_count_not_yet_updated_after_bonus_issue(self):
        # 결과 파일의 PER×순이익 ≈ 2,800억: 새 주식이 반영됐으면 비율을 곱하고, 아직이면 곱하지 않는다
        self.assertEqual(S.past_share_factor(1 / 3, 8500, 2800), 1 / 3)
        self.assertEqual(S.past_share_factor(1 / 3, 2840, 2800), 1.0)
        self.assertEqual(S.past_share_factor(1 / 3, 2840, float("nan")), 1 / 3)

    def test_random_control_counts_split_stock_the_same_way(self):
        prices = R.Prices()
        closes = [(date(2026, 1, 2), 30000.0), (date(2026, 1, 5), 10000.0), (date(2026, 1, 6), 12000.0)]
        with mock.patch.object(bs, "_closes", return_value=(closes, price.break_days(HISTORY))):
            found = R.pick_return(prices, "999999", "2026-01-02", 30000.0, [])
        self.assertAlmostEqual(found, 1.2 * R.KEEP - 1)

    def test_portfolio_compares_each_stock_with_its_own_market(self):
        calendar = pd.to_datetime(["2026-01-02", "2026-01-05"])
        indexes = {"코스피": pd.Series([100.0, 200.0], index=calendar), "코스닥": pd.Series([100.0, 90.0], index=calendar)}
        cache = {"000001": ([("2026-01-02", 100.0), ("2026-01-05", 100.0)], [])}
        for market, expected in (("코스피", 100.0), ("KOSPI", 100.0), ("코스닥", -10.0), ("KOSDAQ", -10.0)):
            frame = pd.DataFrame([{"기준일": "2026-01-02", "종목코드": "000001", "종목명": "가", "시장": market,
                                   "기준가(원)": 100.0, "목표주가(원)": np.nan}])
            with self.subTest(market), mock.patch.object(bs, "FIRST", "2026-01-01"), mock.patch.object(bs, "LAST", "2026-12-31"):
                result = bs.portfolio(frame, indexes, cache)
                self.assertEqual(result["시장"]["누적 수익%(지금까지)"], expected)

    def test_portfolio_counts_split_stock_in_prices_of_the_buy_day(self):
        calendar = pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"])
        closes = [(date(2026, 1, 2), 30000.0), (date(2026, 1, 5), 10000.0), (date(2026, 1, 6), 12000.0)]
        cache = {"999999": (closes, price.break_days(HISTORY))}
        frame = pd.DataFrame([{"기준일": "2026-01-02", "종목코드": "999999", "종목명": "가", "시장": "KOSPI",
                               "기준가(원)": 30000.0, "목표주가(원)": None}])
        with mock.patch.object(bs, "FIRST", "2026-01-01"), mock.patch.object(bs, "LAST", "2026-09-30"):
            result = bs.portfolio(frame, {"코스피": pd.Series([100.0] * 3, index=calendar)}, cache)
        self.assertEqual(result["가격 없음·분할로 뺀 추천"], [])
        self.assertAlmostEqual(result["포트폴리오"]["누적 수익%(지금까지)"], 20.0, delta=0.5)  # 3만 → 1.2만×3


    def test_prices_before_split_are_put_in_new_shares(self):
        S._RAW_HISTORY.pop("999999", None)
        with mock.patch.object(price, "_get_json", return_value=HISTORY):
            found = S.history_loader()("999999", date(2026, 1, 6))
        S._RAW_HISTORY.pop("999999", None)
        np.testing.assert_allclose(found.close, [10000, 10000, 12000])
        np.testing.assert_allclose(found.volume, [300, 300, 300])  # 거래대금은 그대로

    def test_price_analysis_does_not_see_split_as_a_fall(self):
        stock = {"code": "999999", "market_cap": 3.6e10, "shares": 3e6, "market": "코스닥"}
        with mock.patch.object(price, "_get_json", return_value=HISTORY):
            now = price._analyze_one("가", 1e8, stock, None, start=date(2026, 1, 2))
        self.assertAlmostEqual(now["기간변동률(%)"], 20.0)
        self.assertAlmostEqual(now["20일 평균 거래대금(원)"], (3e6 + 3e6 + 3.6e6) / 3)

    def test_past_market_cap_of_split_stock(self):
        stock = {"code": "999999", "market_cap": 3.6e10, "shares": 3e6, "market": "코스닥"}
        with mock.patch.object(price, "_get_json", return_value=HISTORY):  # 분할 하루 뒤: 주식수가 불확실해 제외
            with self.assertRaises(ValueError):
                price._analyze_one("가", 1e8, stock, None, as_of=date(2026, 1, 2), start=date(2026, 1, 2))
        old = {**HISTORY, "rows": [*HISTORY["rows"], ["20260601", 12000, 300]]}
        with mock.patch.object(price, "_get_json", return_value=old):
            past = price._analyze_one("가", 1e8, stock, None, as_of=date(2026, 1, 2), start=date(2026, 1, 2))
        self.assertAlmostEqual(past["시가총액(원)"], 30000 * 1e6)  # 그때는 100만 주
        self.assertEqual(past["현재종가(원)"], 30000)

    def test_old_result_file_supply_score_is_recounted(self):
        sup = pd.DataFrame({"투입률(%)": [2.0, 2.0], "기준일": [20260102, 20260102], "기준일종가(원)": [30000, 10000],
                            "현재종가(원)": [12000, 12000], "수급가격점수": [2 * 160**2 / 100, 128.0]}, index=["999999", "888888"])
        days = [date(2026, 1, 2).toordinal(), date(2026, 1, 6).toordinal()]
        ctx = S.Context.__new__(S.Context)
        ctx._hist = {code: S.History(np.array(days), [10000, 12000], [1, 1]) for code in sup.index}
        found = ctx._supply_scores(sup)
        self.assertAlmostEqual(found["999999"], 2 * 80**2 / 100)  # -60%가 아니라 +20%
        self.assertEqual(found["888888"], 128.0)


if __name__ == "__main__":
    unittest.main()
