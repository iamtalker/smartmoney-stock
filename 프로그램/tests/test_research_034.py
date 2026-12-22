"""연구 034 계산의 핵심: 점수와 12개월 보유 묶음."""
import importlib.util
import unittest
from pathlib import Path

import pandas as pd

spec = importlib.util.spec_from_file_location(
    "r034", Path(__file__).parent.parent / "기록" / "검증기록" / "오늘_실행로그" / "034_한미.py")


@unittest.skipUnless(spec and Path(spec.origin).exists(), "연구 기록은 이 컴퓨터에만 있음")
class Research034Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.r)

    def test_loss_scores_zero_and_missing_is_dropped(self):
        panel = pd.DataFrame({"day": ["d"] * 3, "code": ["a", "b", "c"], "ep": [0.1, -0.1, 0.2],
                              "bp": [1.0, 2.0, None], "op": [1, 2, 3], "mom": [0.1, 0.2, 0.3]})
        out = self.r.score(panel).set_index("code")
        self.assertEqual(list(out.index), ["a", "b"])
        self.assertEqual(out.loc["b", "ep_r"], 0.0)

    def test_bundle_is_held_not_rebalanced(self):
        steps = ["2026-01-31", "2026-02-28", "2026-03-31"]
        values = pd.DataFrame([[1.0, 2.0, 4.0], [1.0, 1.0, 1.0]], index=["a", "b"], columns=steps)
        out = self.r.cohort_returns([["a", "b"], []], values, steps)
        self.assertAlmostEqual(out["2026-02"], 0.5 - self.r.COST)
        self.assertAlmostEqual(out["2026-03"], 2.5 / 1.5 - 1)


if __name__ == "__main__":
    unittest.main()
