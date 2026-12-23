"""버핏 노트: 가치 계산, 판정 순서, 기록이 덧붙기만 하는지, 다른 사이트의 요청 차단."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from smartmoney import buffett_note as n

COMPANY = {"시장": "미국", "코드": "KO", "주가": 60.0, "주식수": 100.0, "가격날짜": "2026-01-02", "통화": "달러"}
INPUTS = {"현금": 700.0, "나쁨": 0, "보통": 0, "좋음": 0, "할인율": 9, "영구성장": 2, "안전마진": 30}


def full_note(**changes):
    return {"답": {q: {"값": "예", "이유": "열 글자가 넘는 이유를 적음"} for q in n.QUESTIONS},
            "글": {w: "열 글자가 넘는 내용을 적음" for w in n.WRITINGS}, "가정": {**INPUTS, **changes}}


class ValueTest(unittest.TestCase):
    def test_same_growth_forever_matches_the_textbook_formula(self):
        # 2%로 영원히 늘면 내년 현금 ÷ (할인율 − 성장률)
        self.assertAlmostEqual(n.present_value(700, 2, 9, 2), 700 * 1.02 / 0.07, places=6)

    def test_implied_growth_reverses_the_value(self):
        self.assertAlmostEqual(n.implied_growth(n.present_value(700, 6.5, 9, 2), 700, 9, 2), 6.5, places=6)
        self.assertIsNone(n.implied_growth(1e12, 1, 9, 2))

    def test_rejects_inputs_that_break_the_formula(self):
        for bad in ({"할인율": 4, "영구성장": 4}, {"현금": -1}, {"보통": 5, "좋음": 1}, {"할인율": "nan"}, {"보통": None}):
            with self.assertRaises(ValueError):
                n.valuation(COMPANY, {**INPUTS, **bad})

    def test_starting_growth_is_capped(self):
        rows = [{"연도": 2016 + i, "영업이익": 100 * 1.3 ** i, "오너어닝": 10.0 + i} for i in range(10)]
        start = n.starting_inputs(rows)
        self.assertEqual((start["나쁨"], start["보통"], start["좋음"], start["과거성장"], start["현금"]), (2, 5, 8, 30, 17))


class VerdictTest(unittest.TestCase):
    def test_business_comes_before_price(self):
        cheap, note = {**COMPANY, "주가": 1.0}, full_note()
        value = n.valuation(cheap, note["가정"])
        self.assertEqual(n.verdict(cheap, note, value)["상태"], "내 기준 충족")
        note["답"]["해자"]["값"] = "모름"
        self.assertEqual(n.verdict(cheap, note, value)["상태"], "모름")
        note["답"] = {"경영진": {"값": "아니오", "이유": ""}}
        self.assertEqual(n.verdict(cheap, note, value)["상태"], "패스")

    def test_price_steps_and_missing_reason(self):
        note = full_note()
        value = n.valuation(COMPANY, note["가정"])
        for price, state in ((value["사도되는가격"], "내 기준 충족"), (value["보통"], "기다림"), (value["보통"] + 1, "비쌈")):
            self.assertEqual(n.verdict({**COMPANY, "주가": price}, note, value)["상태"], state)
        note["글"]["철회조건"] = "짧음"
        self.assertEqual(n.verdict({**COMPANY, "주가": 1.0}, note, value)["상태"], "조사 중")


class PriceTest(unittest.TestCase):
    def test_open_market_price_is_not_a_close(self):
        self.assertEqual(n._closed_day(pd.Timestamp("2026-12-23 11:00")), "20261222")
        self.assertEqual(n._closed_day(pd.Timestamp("2026-12-23 17:30")), "20261223")

    def test_failed_download_keeps_old_prices_and_waits(self):
        from smartmoney import overseas
        from smartmoney.analysis import kis

        with tempfile.TemporaryDirectory() as folder, patch.object(overseas, "overseas_dir", return_value=Path(folder)), \
                patch.object(kis, "load_keys", side_effect=RuntimeError) as keys, patch.object(n, "_RETRY_AT", 0.0):
            old = overseas.price_path(Path(folder) / "us", "NYS", "KO")
            overseas.save_prices(old, [{"xymd": "20260102", "clos": 60, "tvol": 10, "tamt": 600}])
            before = old.read_bytes()
            for _ in range(2):
                self.assertEqual(n._latest_prices("NYS", "KO")["adj"].iloc[-1], 60)
            self.assertEqual(keys.call_count, 1)
            self.assertEqual(old.read_bytes(), before)


class RecordTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        change = patch.object(n, "FOLDER", Path(folder.name) / "노트")
        change.start()
        self.addCleanup(change.stop)

    def test_decisions_are_only_added_and_keep_old_reasons(self):
        n.record_decision(COMPANY, "코카콜라", full_note(), "매수")
        before = (n.FOLDER / "결정.jsonl").read_bytes()
        n.record_decision({**COMPANY, "주가": 1.0}, "코카콜라", full_note(), "매수")
        self.assertTrue((n.FOLDER / "결정.jsonl").read_bytes().startswith(before))
        first, second = n.load_decisions()
        value = n.valuation(COMPANY, INPUTS)
        self.assertEqual(first["기준밖"], COMPANY["주가"] > value["사도되는가격"])
        self.assertFalse(second["기준밖"])
        with self.assertRaises(ValueError):
            n.record_decision(COMPANY, "코카콜라", full_note(), "몰빵")

    def test_score_compares_on_the_same_last_day(self):
        n.record_decision(COMPANY, "코카콜라", full_note(), "패스")
        days = pd.to_datetime(["2026-01-02", "2026-02-02", "2026-03-02"])
        row = n.scoreboard(n.load_decisions(), lambda *a: pd.Series([50.0, 60, 90], days),
                           lambda market: pd.Series([100.0, 110], days[:2]))[0]
        self.assertAlmostEqual(row["수익"], 20)  # 지수가 있는 2월까지만
        self.assertAlmostEqual(row["지수"], 10)

    def test_only_this_page_can_write(self):
        server = n.make_server(0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        address = f"http://127.0.0.1:{server.server_port}"

        def call(path, body=None, **headers):
            request = urllib.request.Request(address + path, None if body is None else json.dumps(body).encode(), headers)
            try:
                with urllib.request.urlopen(request, timeout=5) as reply:
                    return reply.status, reply.read().decode("utf-8")
            except urllib.error.HTTPError as error:
                with error:
                    return error.code, error.read().decode("utf-8")

        token = server.RequestHandlerClass.token
        self.assertEqual(call("/")[0], 200)
        self.assertEqual(call("/", Host="evil.example")[0], 403)
        self.assertEqual(call("/note", {})[0], 403)
        body = {"시장": "미국", "코드": "KO", "이름": "코카콜라", "노트": {**full_note(), "모르는것": 1}, "결정": "관찰"}
        with patch.object(n, "load_company", return_value=COMPANY):
            self.assertEqual(call("/decide", body, **{"X-Note": token})[0], 200)
        self.assertEqual(n.load_decisions()[0]["결정"], "관찰")
        self.assertNotIn("모르는것", n.load_notes()["미국:KO"])


if __name__ == "__main__":
    unittest.main()
