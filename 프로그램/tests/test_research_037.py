"""해자 목록 월간 기록(037)의 핵심: 달마다 마지막 날, 싼 정도, 덮어쓰지 않음."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

import pandas as pd

path = Path(__file__).parent.parent / "기록" / "검증기록" / "오늘_실행로그" / "037_해자_위치.py"


@unittest.skipUnless(path.exists(), "연구 기록은 이 컴퓨터에만 있음")
class Research037Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("r037", path)
        cls.r = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.r)

    def test_last_day_of_each_month(self):
        self.assertEqual(self.r.last_of_month(["2026-11-26", "2026-12-04", "2026-11-02"]), ["2026-11-26", "2026-12-04"])

    def test_report_is_used_only_after_its_deadline(self):
        self.assertEqual(self.r.report_on("2026-12-18"), (2026, "11014"))  # 3분기
        self.assertEqual(self.r.report_on("2026-02-27"), (2025, "11014"))  # 사업보고서는 아직

    def test_position_and_missing_history(self):
        ep = pd.DataFrame({"a": [0.10] * 24 + [0.20], "b": [None] * 20 + [0.1] * 5}, index=[f"2026-{i:02d}" for i in range(25)])
        operating = pd.DataFrame({"a": [100.0] * 24 + [120.0]}, index=ep.index)
        table = self.r.positions(ep, operating, {"a": "가", "b": "나", "c": "다"}, "한국").set_index("코드")
        self.assertEqual((table.at["a", "셋 다"], table.at["b", "셋 다"]), ("자료 부족", "자료 부족"))  # 1년 전 달이 없음
        self.assertEqual((table.at["a", "PER"], table.at["a", "자기 3년 중 싼 정도%"], table.at["a", "R1"]), (5.0, 96, True))
        self.assertEqual((table.at["b", "R1"], table.at["c", "R1"]), ("자료 부족", "자료 부족"))

    def test_growth_compares_same_month_last_year(self):
        index = [str(p) + "-28" for p in pd.period_range("2024-12", "2026-12", freq="M")]
        operating = pd.DataFrame({"a": [100.0] * 24 + [120.0], "loss": [-1.0] * 24 + [5.0]}, index=index)
        found = self.r.growth(operating)
        self.assertAlmostEqual(found["a"], 20.0)
        self.assertTrue(pd.isna(found["loss"]))
        ep = pd.DataFrame({"a": [0.10] * 24 + [0.20]}, index=index)
        self.assertTrue(self.r.positions(ep, operating, {"a": "가"}, "한국").at[0, "셋 다"])

    def test_record_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            table = pd.DataFrame({"기준일": ["2026-12-18", "2026-12-21"], "PER": [1, 2]})
            saved = self.r.save(table, Path(folder))
            self.assertEqual(saved.name, "2026-12-21.csv")
            self.assertIsNone(self.r.save(table.assign(PER=9), Path(folder)))
            self.assertEqual(pd.read_csv(saved)["PER"].tolist(), [1, 2])


if __name__ == "__main__":
    unittest.main()
