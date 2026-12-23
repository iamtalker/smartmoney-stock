"""연구 042 계산의 핵심: 한도에서 사서 좋을 때 가치를 넘으면 팔고, 그 사이·빈 달은 유지."""
import importlib.util
import unittest
from pathlib import Path

import pandas as pd

path = Path(__file__).parent.parent / "기록" / "검증기록" / "오늘_실행로그" / "042_버핏노트.py"


@unittest.skipUnless(path.exists(), "연구 기록은 이 컴퓨터에만 있음")
class Research042Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("r042", path)
        cls.r = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.r)

    def test_buy_at_limit_and_sell_above_good_value(self):
        cap = pd.DataFrame({"a": [80, 70, 95, None, 131, 90], "b": [70, 71, 71, 71, 71, 71]}, dtype=float)
        limit = pd.DataFrame({"a": [70.0] * 6, "b": [70, 0, 0, 0, 0, 0]}, dtype=float)
        good = pd.DataFrame({"a": [130.0] * 6, "b": [130, 0, 0, 0, 0, 0]}, dtype=float)
        hold = self.r.holdings(cap, limit, good)
        self.assertEqual(hold["a"].tolist(), [False, True, True, True, False, False])
        self.assertEqual(hold["b"].tolist(), [True, False, False, False, False, False])  # 가치를 잴 수 없게 되면 판다

    def test_lines_need_seven_years_and_positive_cash(self):
        rows = [{"연도": 2010 + i, "영업이익": 100.0, "오너어닝": 70.0} for i in range(7)]
        limit, base, good = self.r.lines(rows)
        self.assertAlmostEqual(limit, base * 0.7)
        self.assertLess(base, good)
        self.assertIsNone(self.r.lines(rows[:6]))
        self.assertEqual(self.r.lines([{**x, "오너어닝": -1.0} for x in rows]), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
