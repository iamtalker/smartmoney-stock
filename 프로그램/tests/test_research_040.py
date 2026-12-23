"""연구 040 계산의 핵심: 12월 말 비율 되돌리기와 하락폭·회복 기간."""
import importlib.util
import unittest
from pathlib import Path

import pandas as pd

path = Path(__file__).parent.parent / "기록" / "검증기록" / "오늘_실행로그" / "040_자산배분.py"


@unittest.skipUnless(path.exists(), "연구 기록은 이 컴퓨터에만 있음")
class Research040Test(unittest.TestCase):
    def test_rebalances_in_december_and_measures_fall(self):
        spec = importlib.util.spec_from_file_location("r040", path)
        r = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(r)
        months = pd.period_range("2000-11", periods=4, freq="M")
        prices = pd.DataFrame({"a": [100.0, 200, 100, 200], "b": [100.0] * 4}, index=months)
        w = r.wealth(prices, (.5, .5))
        self.assertEqual([round(x, 6) for x in w], [1, 1.5, 1.125, 1.5])  # 되돌리지 않으면 1, 1.5, 1, 1.5
        m = r.measures(w)
        self.assertAlmostEqual(m["최대하락%"], -25)
        self.assertEqual(m["회복까지 최장(월)"], 1)


if __name__ == "__main__":
    unittest.main()
