"""연구 038 계산의 핵심: 성장 신호와 12개월 뒤 수익."""
import importlib.util
import unittest
from pathlib import Path

import pandas as pd

path = Path(__file__).parent.parent / "기록" / "검증기록" / "오늘_실행로그" / "038_해자_신호.py"


@unittest.skipUnless(path.exists(), "연구 기록은 이 컴퓨터에만 있음")
class Research038Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("r038", path)
        cls.r = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.r)

    def test_growth_needs_profit_a_year_ago_and_ten_percent(self):
        operating = pd.DataFrame({"a": [100.0] * 12 + [110.0, 109.0], "b": [-5.0] * 12 + [50.0, 50.0], "c": [None] * 12 + [9.0, 9.0]})
        found = self.r.growing(operating)
        self.assertEqual(found.iloc[12].tolist(), [True, False, False])
        self.assertFalse(found.iloc[13].any() or found.iloc[:12].any().any())

    def test_forward_uses_price_twelve_months_later_and_skips_unfinished(self):
        price = pd.DataFrame({"a": [100.0] * 12 + [150.0, 150.0], "b": [100.0] * 12 + [130.0, 130.0]})
        hold = pd.DataFrame({"a": [True] + [False] * 11 + [True], "b": [False] * 13})
        self.assertEqual(tuple(round(x, 6) for x in self.r.forward(hold, price, 0)), (50.0, 10.0, 1))


if __name__ == "__main__":
    unittest.main()
