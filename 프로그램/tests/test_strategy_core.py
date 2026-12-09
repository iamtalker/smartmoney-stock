"""strategy.py 의 순수 계산·글자 변환·저장 시험 (네트워크·실제 자료 없음)."""
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np

from smartmoney import strategy as st


class NormalizeTests(unittest.TestCase):
    def test_operators(self):
        self.assertEqual(st.normalize("A & B").split(), ["A", "and", "B"])
        self.assertEqual(st.normalize("A | B").split(), ["A", "or", "B"])
        self.assertEqual(st.normalize("!A").split(), ["not", "A"])

    def test_not_equal_and_double_ops_kept_sane(self):
        self.assertIn("!=", st.normalize("A != B"))
        self.assertEqual(st.normalize("A && B").split(), ["A", "and", "B"])
        self.assertEqual(st.normalize("A || B").split(), ["A", "or", "B"])

    def test_string_literals_untouched(self):
        self.assertEqual(st.normalize("업종 == 'a&b|c!d'"), "업종 == 'a&b|c!d'")


class NumberTests(unittest.TestCase):
    def test_to_float(self):
        self.assertEqual(st._to_float("3.5"), 3.5)
        self.assertTrue(math.isnan(st._to_float(None)))
        self.assertTrue(math.isnan(st._to_float("abc")))

    def test_ma(self):
        close = np.array([1.0, 2.0, 3.0, 4.0])
        self.assertEqual(st._ma(close, 2), 3.5)
        self.assertTrue(math.isnan(st._ma(close, 5)))

    def test_ema_first_value_and_constant(self):
        self.assertEqual(st._ema(np.array([5.0, 5.0, 5.0]), 3)[-1], 5.0)
        out = st._ema(np.array([1.0, 2.0]), 3)  # alpha = 0.5
        self.assertEqual(out[0], 1.0)
        self.assertAlmostEqual(out[1], 1.5)

    def test_rsi(self):
        self.assertEqual(st._rsi(np.arange(1.0, 30.0), 14), 100.0)        # 계속 오르면 100
        self.assertEqual(st._rsi(np.arange(30.0, 1.0, -1.0), 14), 0.0)    # 계속 내리면 0
        self.assertTrue(math.isnan(st._rsi(np.arange(1.0, 10.0), 14)))   # 자료 부족
        zigzag = np.array([10.0, 11.0] * 20)
        self.assertTrue(0 < st._rsi(zigzag, 14) < 100)

    def test_macd_needs_35_bars(self):
        line, sig = st._macd_parts(np.arange(1.0, 30.0))
        self.assertTrue(math.isnan(line) and math.isnan(sig))
        line, sig = st._macd_parts(np.arange(1.0, 60.0))
        self.assertGreater(line, 0)  # 상승 추세

    def test_streak(self):
        self.assertEqual(st._streak(np.array([5.0, 4.0, 5.0, 6.0, 7.0]), up=True), 3.0)
        self.assertEqual(st._streak(np.array([5.0, 6.0, 5.0, 4.0]), up=False), 2.0)
        self.assertEqual(st._streak(np.array([5.0, 6.0, 7.0, 6.0]), up=True), 0.0)

    def test_cross(self):
        # 앞 구간은 내림, 마지막에 급등 → 5일선이 10일선을 위로 뚫음
        close = [10.0] * 10 + [9.0, 8.0, 7.0, 6.0, 5.0, 30.0]
        h = st.History(list(range(len(close))), close, [1] * len(close))
        self.assertEqual(st._cross(h, 3, 10, 0, golden=True), 1.0)
        self.assertEqual(st._cross(h, 3, 10, 0, golden=False), 0.0)
        short = st.History([0, 1], [1.0, 2.0], [1, 1])
        self.assertEqual(st._cross(short, 5, 20, 3, golden=True), 0.0)


class TextConversionTests(unittest.TestCase):
    def test_defs_roundtrip(self):
        defs = {"a": "per < 10", "b_1": "pbr > 1 and a"}
        self.assertEqual(st.defs_from_text(st.defs_to_text(defs)), defs)

    def test_defs_errors(self):
        with self.assertRaises(st.StrategyError):
            st.defs_from_text("이름만 있고 식 없음")
        with self.assertRaises(st.StrategyError):
            st.defs_from_text("1abc = 3")

    def test_order_roundtrip_and_errors(self):
        order = [{"값": "per", "방향": "낮은순"}, {"값": "roe", "방향": "높은순"}]
        self.assertEqual(st.order_from_text(st.order_to_text(order)), order)
        with self.assertRaises(st.StrategyError):
            st.order_from_text("위로 | per")
        with self.assertRaises(st.StrategyError):
            st.order_from_text("낮은순 per")

    def test_sells_roundtrip_and_validation(self):
        sells = [{"이름": "1차", "비중": 50, "가격": "기준가*1.2"}, {"이름": "2차", "비중": 50, "가격": "기준가*1.5"}]
        self.assertEqual(st.sells_from_text(st.sells_to_text(sells)), sells)
        with self.assertRaises(st.StrategyError):
            st.sells_from_text("1차 | 50 | 기준가*1.2")            # 합이 100이 아님
        with self.assertRaises(st.StrategyError):
            st.sells_from_text("1차 | 많이 | 기준가")             # 비중이 숫자가 아님
        with self.assertRaises(st.StrategyError):
            st.sells_from_text("1차 | 100")                       # 칸 부족


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_slug(self):
        self.assertEqual(st._slug(' a/b:c? '), "a_b_c_")
        with self.assertRaises(st.StrategyError):
            st._slug("   ")

    def test_save_load_list(self):
        s = st.Strategy(이름="시험전략", 거르기="참")
        st.save(s, self.folder)
        self.assertEqual(st.list_strategies(self.folder), ["시험전략"])
        self.assertEqual(st.load("시험전략", self.folder).이름, "시험전략")

    def test_load_missing(self):
        with self.assertRaises(st.StrategyError):
            st.load("없음", self.folder)

    def test_save_no_overwrite(self):
        s = st.Strategy(이름="중복")
        st.save(s, self.folder)
        with self.assertRaises(st.StrategyError):
            st.save(s, self.folder, overwrite=False)

    def test_create_copy_and_duplicate(self):
        st.save(st.Strategy(이름="원본", 설명="x"), self.folder)
        copy = st.create("복사", base="원본", folder=self.folder)
        self.assertEqual(copy.설명, "x")
        with self.assertRaises(st.StrategyError):
            st.create("복사", folder=self.folder)

    def test_bad_expression_rejected_on_save(self):
        with self.assertRaises(st.StrategyError):
            st.save(st.Strategy(이름="나쁨", 거르기="없는이름_zzz > ("), self.folder)

    def test_list_skips_broken_json(self):
        (self.folder / "깨짐.json").write_text("{not json", encoding="utf-8")
        st.save(st.Strategy(이름="정상"), self.folder)
        self.assertEqual(st.list_strategies(self.folder), ["정상"])

    def test_from_dict_requires_name(self):
        with self.assertRaises(st.StrategyError):
            st.Strategy.from_dict({"설명": "이름 없음"})


if __name__ == "__main__":
    unittest.main()
