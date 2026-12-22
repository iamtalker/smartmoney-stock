"""연구 035 계산의 핵심: 신호와 달 수익률."""
import importlib.util
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

path = Path(__file__).parent.parent / "기록" / "검증기록" / "오늘_실행로그" / "035_해자.py"


@unittest.skipUnless(path.exists(), "연구 기록은 이 컴퓨터에만 있음")
class Research035Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("r035", path)
        cls.r = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.r)

    def ep(self, last):
        values = [0.10] * 23 + list(last)
        return pd.DataFrame({"a": values}, index=[f"m{i:02d}" for i in range(len(values))])

    def test_no_signal_before_enough_history(self):
        hold, start = self.r.signals(self.ep([0.10]))
        self.assertEqual(start, 23)

    def test_buy_cheap_and_keep_until_expensive(self):
        hold, _ = self.r.signals(self.ep([0.20, 0.12, 0.05, -0.1]))
        self.assertEqual(list(hold["R2"]["a"].iloc[23:]), [True, True, False, False])
        self.assertFalse(hold["R1"]["a"].iloc[-1])  # 적자는 사지 않는다

    def test_return_charges_cost_and_cash_is_zero(self):
        hold = pd.DataFrame({"a": [True, False]}, index=["2026-01-31", "2026-02-28"])
        price = pd.DataFrame({"a": [100.0, 110.0, 55.0]}, index=["2026-01-31", "2026-02-28", "2026-03-31"])
        out = self.r.returns(hold, price, 0)
        self.assertAlmostEqual(out["2026-02"], 0.10 - self.r.COST)
        self.assertAlmostEqual(out["2026-03"], -self.r.COST)  # 판 비용만, 하락은 안 맞음

    def test_missing_price_is_not_bought(self):
        hold = pd.DataFrame({"a": [True], "b": [True]}, index=["2026-01-31"])
        price = pd.DataFrame({"a": [100.0, 120.0], "b": [np.nan, 50.0]}, index=["2026-01-31", "2026-02-28"])
        self.assertAlmostEqual(self.r.returns(hold, price, 0)["2026-02"], 0.2 - self.r.COST)

    def test_share_count_in_millions_is_scaled(self):
        _, weighted = self.r.fix_share_units(([], [("f", "e", 706.6), ("f", "e", 7.0e8)]))
        self.assertEqual([row[2] for row in weighted], [706.6e6, 7.0e8])


if __name__ == "__main__":
    unittest.main()
