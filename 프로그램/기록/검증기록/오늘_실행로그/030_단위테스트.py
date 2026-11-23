"""Focused checks for exec_lag and turnover arithmetic; run by Claude in the project venv."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import pandas as pd

from smartmoney.portfolio_reinvest import portfolio_reinvest

ROOT = Path(__file__).resolve().parents[3]
CALC_PATH = Path(__file__).resolve().with_name("030_성과_계산.py")
spec = importlib.util.spec_from_file_location("performance_030", CALC_PATH)
calc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(calc)


class PortfolioLagTests(unittest.TestCase):
    def setUp(self):
        self.days = ["2025-01-01"]
        calendar = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"])
        self.indexes = {"코스피": pd.Series([100.0, 100.0, 100.0], index=calendar)}
        self.picks = pd.DataFrame([{"기준일": "2025-01-01", "종목코드": "000001",
                                    "기준가(원)": 10.0, "매도1": 100.0, "매도2": 200.0}])
        self.cache = {"000001": ([(str(d.date()), p) for d, p in zip(calendar, (10, 20, 30))], [])}

    def test_lag_one_uses_next_trading_session_close(self):
        same = portfolio_reinvest(self.days, self.picks, self.indexes, self.cache,
                                  "2025-01-01", 1, sell_mode="A", exec_lag=0)
        delayed = portfolio_reinvest(self.days, self.picks, self.indexes, self.cache,
                                     "2025-01-01", 1, sell_mode="A", exec_lag=1)
        # With no sale triggered, a 10 close versus 20 close entry yields exactly
        # twice the marked value at the final 30 close.
        self.assertAlmostEqual(float(same["nav"].iloc[-1]), 2 * float(delayed["nav"].iloc[-1]), places=10)

    def test_turnover_matches_buy_sum_over_mean_account_value(self):
        result = portfolio_reinvest(self.days, self.picks, self.indexes, self.cache,
                                    "2025-01-01", 1, sell_mode="A")
        row = calc._row("v9", "2025-01-01", 1, "일시금", 0, result)
        expected = result["매수금액 합"] / (result["경과일"] / 365.2425) / result["평균 계좌 가치"] * 100
        self.assertAlmostEqual(row["연 회전율%"], expected, places=12)
        self.assertAlmostEqual(result["매수금액 합"], 1.0, places=12)

    def test_default_and_explicit_zero_are_identical(self):
        default = portfolio_reinvest(self.days, self.picks, self.indexes, self.cache,
                                     "2025-01-01", 1)
        explicit = portfolio_reinvest(self.days, self.picks, self.indexes, self.cache,
                                      "2025-01-01", 1, exec_lag=0)
        self.assertTrue(default["nav"].equals(explicit["nav"]))
        self.assertEqual(default["CAGR%"], explicit["CAGR%"])

    def test_first_n5_case_matches_016_reference(self):
        ref_path = ROOT / "기록" / "검증기록" / "오늘_실행로그" / "016_재투자_시작점별.csv"
        reference = pd.read_csv(ref_path, dtype={"시작일": str, "방식": str, "매도방식": str}, encoding="utf-8-sig")
        starts = reference.loc[(reference["N"] == 5) & reference["매도방식"].eq("A"), "시작일"]
        start = str(starts.iloc[0])
        inputs = calc.load_inputs(calc.LOG / "009_기준선_추천_537건.csv",
                                  calc.LOG / "009_기준선_추천_537건.csv")
        days, picks, indexes, cache, _, _, _ = inputs
        ref = reference[(reference["N"] == 5) & reference["매도방식"].eq("A")
                        & (reference["시작일"] == start) & (reference["방식"] == "일시금")].iloc[0]
        default = portfolio_reinvest(days, picks["v9"], indexes, cache, start, 5, False, sell_mode="A")
        explicit = portfolio_reinvest(days, picks["v9"], indexes, cache, start, 5, False,
                                      sell_mode="A", exec_lag=0)
        self.assertEqual(round(float(default["CAGR%"]), 2), round(float(ref["CAGR%"]), 2))
        self.assertEqual(round(float(default["MDD%"]), 2), round(float(ref["MDD%"]), 2))
        self.assertTrue(default["nav"].equals(explicit["nav"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
