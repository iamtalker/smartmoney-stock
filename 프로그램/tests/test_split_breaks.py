"""분할·병합이 있는 종목을 과거 채점에서 빼지 않고 비율로 맞춰 센다."""
import unittest
from datetime import date
from unittest import mock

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


if __name__ == "__main__":
    unittest.main()
