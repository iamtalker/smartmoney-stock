"""연구 039 계산의 핵심: 산 달부터 정해진 개월 뒤 수익과 같은 달 목록 평균."""
import importlib.util
import unittest
from pathlib import Path

import pandas as pd

path = Path(__file__).parent.parent / "기록" / "검증기록" / "오늘_실행로그" / "039_해자_오래보유.py"


@unittest.skipUnless(path.exists(), "연구 기록은 이 컴퓨터에만 있음")
class Research039Test(unittest.TestCase):
    def test_held_compares_with_list_bought_same_month(self):
        spec = importlib.util.spec_from_file_location("r039", path)
        r = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(r)
        price = pd.DataFrame({"a": [100.0, 100, 150, 300], "b": [100.0, 100, 110, 100], "c": [100.0, 1, 1, 1]})
        known = pd.DataFrame({"a": [True] * 3, "b": [True] * 3, "c": [False] * 3})
        picked = pd.DataFrame({"a": [True, False, True], "b": [False] * 3, "c": [True] * 3})
        out = r.held(picked, known, price, 2)
        self.assertEqual(out.index.tolist(), [0])  # 1은 자료 없는 c뿐, 2는 아직 2개월이 안 지남
        self.assertEqual([round(x, 6) for x in out.loc[0]], [50.0, 30.0, 1, 1])


if __name__ == "__main__":
    unittest.main()
