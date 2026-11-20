import json
import subprocess
import tempfile
import unittest
import queue
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from smartmoney import ai_review
from smartmoney import gui_excel


class ReviewTests(unittest.TestCase):
    def setUp(self):
        ai_review._CACHE.clear()

    def _mock_run(self, args, **kwargs):
        if args[1:3] == ["login", "status"]:
            return "Logged in using ChatGPT"
        target = Path(args[args.index("--output-last-message") + 1])
        target.write_text(json.dumps([{"code": "005930", "status": "통과", "reason": "ROE 확인", "evidence": ["ROE"]}], ensure_ascii=False), encoding="utf-8")
        return ""

    def test_append_preserves_successful_batch_when_later_batch_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "batches.xlsx"
            source = pd.DataFrame([
                {"추천순위": rank, "종목명": f"종목{rank}", "종목코드": f"{rank:06d}", "ROE(%)": rank}
                for rank in range(1, 5)
            ])
            source.to_excel(path, sheet_name="v9 가치 추천", index=False)
            first_batch = [
                {"종목코드": f"{rank:06d}", "AI 검토": "통과", "검토 이유": "정상 검토", "긍정 요인": "", "위험·확인 사항": "", "다음 점검 조언": "", "근거": "ROE", "상세 검토": []}
                for rank in range(1, 4)
            ]
            with patch.object(ai_review, "review_rows", side_effect=[first_batch, ai_review.ReviewError("묶음 시간 초과")]):
                ai_review.append_review_sheet(path, source, "Codex", "gpt-6-luna")
            result = pd.read_excel(path, sheet_name="AI 검토", dtype={"종목코드": str})
            self.assertEqual(result["종목코드"].tolist(), ["000001", "000002", "000003", "000004"])
            self.assertEqual(result["AI 검토"].tolist(), ["통과", "통과", "통과", "자료 부족"])

    @patch.object(ai_review, "_auth")
    @patch.object(ai_review, "_run")
    @patch.object(ai_review, "cli_path", return_value="codex.exe")
    def test_valid_review_cache_and_formula_sanitizing(self, _cli, run, _auth):
        run.side_effect = self._mock_run
        rows = [{"추천순위": 1, "종목명": "삼성전자", "종목코드": "005930", "ROE": 12}]
        result = ai_review.review_rows(rows, "Codex", "gpt-6-luna")
        self.assertEqual(result[0]["AI 검토"], "통과")
        run.reset_mock()
        self.assertEqual(ai_review.review_rows(rows, "Codex", "gpt-6-luna"), result)
        run.assert_not_called()
        self.assertEqual(ai_review._safe("=1+1"), "'=1+1")

    @patch.object(ai_review, "_auth")
    @patch.object(ai_review, "_run")
    @patch.object(ai_review, "cli_path", return_value="codex.exe")
    def test_rejects_unprovided_evidence(self, _cli, run, _auth):
        def write_invalid(args, **kwargs):
            Path(args[args.index("--output-last-message") + 1]).write_text(
                '[{"code":"005930","status":"통과","reason":"ok","evidence":["없는 항목"]}]', encoding="utf-8")
            return ""
        run.side_effect = write_invalid
        with self.assertRaises(ai_review.ReviewError):
            ai_review.review_rows([{"종목명": "A", "종목코드": "005930", "ROE": 1}], "Codex", "gpt-6-luna")

    @patch.object(ai_review.subprocess, "run", side_effect=ai_review.subprocess.TimeoutExpired("codex", 1))
    def test_timeout_is_reported(self, _run):
        with self.assertRaisesRegex(ai_review.ReviewError, "시간이 초과"):
            ai_review._run(["codex"], timeout=1)

    def test_provider_model_mapping(self):
        self.assertEqual(ai_review.MODELS["Codex"]["GPT-6 Luna"], "gpt-6-luna")
        self.assertEqual(ai_review.MODELS["Claude Code"]["Haiku"], "haiku")
        with self.assertRaises(ai_review.ReviewError):
            ai_review.review_rows([], "Claude Code", "gpt-6-luna")

    @patch.object(ai_review, "_run", return_value='{"loggedIn":false,"authMethod":"claude.ai","apiProvider":"firstParty"}')
    @patch.object(ai_review, "cli_path", return_value="claude.exe")
    def test_rejects_non_subscription_auth(self, _cli, run):
        with self.assertRaisesRegex(ai_review.ReviewError, "구독 로그인이"):
            ai_review._auth("Claude Code", "claude.exe")
        self.assertEqual(run.call_count, 1)

    @patch.object(ai_review.subprocess, "run")
    def test_codex_auth_marker_on_stderr(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "", "Logged in using ChatGPT\n")
        ai_review._auth("Codex", "codex")
        run.assert_called_once()
        self.assertTrue(run.call_args.kwargs["capture_output"])

    @patch.object(ai_review, "_run", return_value="Logged in using ChatGPT\nAPI key configured")
    def test_rejects_ambiguous_codex_api_status(self, _run):
        with self.assertRaisesRegex(ai_review.ReviewError, "구독 로그인이"):
            ai_review._auth("Codex", "codex")

    def test_append_numeric_codes_rank_whitelist_and_atomic_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "numeric.xlsx"
            source = pd.DataFrame([
                {"추천순위": 2, "종목명": "B", "종목코드": 9970, "ROE(%)": 3, "목표주가(원)": 999, "메모": "private"},
                {"추천순위": 1, "종목명": "A", "종목코드": 33270, "PER": 8, "1차 매도가(원)": 888},
            ])
            source.to_excel(path, sheet_name="v9 가치 추천", index=False)
            with patch.object(ai_review, "review_rows", return_value=[
                {"종목코드": "033270", "AI 검토": "자료 부족", "검토 이유": "근거 부족", "근거": "PER"},
                {"종목코드": "009970", "AI 검토": "주의", "검토 이유": "검토", "근거": "ROE(%)"},
            ]) as review:
                ai_review.append_review_sheet(path, source, "Codex", "gpt-6-luna")
                stocks = review.call_args.args[0]
                self.assertEqual([x["종목코드"] for x in stocks], ["033270", "009970"])
                self.assertNotIn("목표주가(원)", stocks[0])
                self.assertNotIn("메모", stocks[1])
            original = path.read_bytes()
            with patch.object(ai_review, "review_rows", side_effect=ai_review.ReviewError("bad")):
                failure_notes = ai_review.append_review_sheet(path, source, "Codex", "gpt-6-luna")
            self.assertTrue(failure_notes)
            with pd.ExcelFile(path) as book:
                self.assertIn("AI 검토", book.sheet_names)
                self.assertIn("v9 가치 추천", book.sheet_names)
            result = pd.read_excel(path, sheet_name="AI 검토")
            self.assertEqual(result.iloc[0]["AI 검토"], "자료 부족")
            self.assertEqual(result.iloc[1]["AI 검토"], "자료 부족")
            self.assertIn("033270", " ".join(failure_notes))
            self.assertIn("009970", " ".join(failure_notes))
            preserved = pd.read_excel(path, sheet_name="v9 가치 추천")
            pd.testing.assert_frame_equal(preserved, source)
            self.assertEqual(list(Path(temp).glob("*.xlsx")), [path])

    @patch.object(ai_review, "append_review_sheet", return_value=[])
    def test_post_save_review_uses_direct_options_and_asof(self, append):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v9.xlsx"
            pd.DataFrame([{"추천순위": 1, "종목명": "A", "종목코드": "033270", "ROE(%)": 12}]).to_excel(
                path, sheet_name="v9 가치 추천", index=False)
            note = gui_excel.post_save_ai_review(path, ("Codex", "GPT-6 Luna"), pd.Timestamp("2026-11-20").date(), None)
            self.assertEqual(note, "AI 검토 시트를 추가했습니다.")
            args = append.call_args.args
            self.assertEqual(args[2:], ("Codex", "gpt-6-luna"))
            self.assertEqual(args[1].iloc[0]["기준일"], "2026-11-20")

    @patch.object(ai_review, "review_rows", return_value=[{
        "종목코드": "033270", "AI 검토": "통과", "검토 이유": "근거 확인",
        "긍정 요인": "", "위험·확인 사항": "", "다음 점검 조언": "",
        "근거": "ROE(%)=12", "상세 검토": [{
            "검토 영역": "수익성·현금흐름", "항목 판정": "통과", "분석": "ROE 확인", "근거": "ROE(%)=12",
        }],
    }])
    def test_post_save_writes_real_review_sheets(self, _review):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v9.xlsx"
            pd.DataFrame([{
                "추천순위": 1, "종목명": "A", "종목코드": "033270", "ROE(%)": 12,
            }]).to_excel(path, sheet_name="v9 가치 추천", index=False)
            note = gui_excel.post_save_ai_review(
                path, ("Codex", "GPT-6 Luna"), pd.Timestamp("2026-11-20").date(), None,
            )
            self.assertEqual(note, "AI 검토 시트를 추가했습니다.")
            with pd.ExcelFile(path) as book:
                self.assertEqual(book.sheet_names, ["v9 가치 추천", "AI 검토", "AI 검토 상세"])

    def test_failure_reason_writes_real_review_sheet(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "failure.xlsx"
            source = pd.DataFrame([{"종목명": "A", "종목코드": "033270"}])
            source.to_excel(path, sheet_name="진단 요약", index=False)
            ai_review.append_review_sheet(
                path, source, "Codex", "gpt-6-luna", failure_reason="테스트 실패",
            )
            with pd.ExcelFile(path) as book:
                self.assertEqual(book.sheet_names, ["진단 요약", "AI 검토", "AI 검토 상세"])
            result = pd.read_excel(path, sheet_name="AI 검토")
            self.assertEqual(result.iloc[0]["AI 검토"], "자료 부족")

    @patch.object(gui_excel, "log_error")
    def test_open_workbook_permission_error_is_actionable(self, log_error):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v9.xlsx"
            pd.DataFrame([{"종목명": "A", "종목코드": "033270", "ROE(%)": 12}]).to_excel(
                path, sheet_name="v9 가치 추천", index=False,
            )
            with patch.object(ai_review, "review_rows", return_value=[{
                "종목코드": "033270", "AI 검토": "통과", "검토 이유": "ok",
                "긍정 요인": "", "위험·확인 사항": "", "다음 점검 조언": "", "근거": "",
                "상세 검토": [],
            }]), patch.object(ai_review.os, "replace", side_effect=PermissionError("locked")):
                note = gui_excel.post_save_ai_review(
                    path, ("Codex", "GPT-6 Luna"), pd.Timestamp("2026-11-20").date(), None,
                )
            self.assertIn("엑셀 파일을 닫고 다시 실행", note)
            log_error.assert_called_once()
            self.assertIn("엑셀 파일을 닫고 다시 실행", str(log_error.call_args.args[1]))

    @patch.object(gui_excel, "post_save_ai_review", return_value="AI 검토 시트를 추가했습니다.")
    @patch.object(gui_excel, "write_analysis_report")
    @patch.object(gui_excel, "missing_data_warnings", return_value=[])
    @patch.object(gui_excel, "analyze_prices")
    @patch.object(gui_excel, "universe_with_codes")
    @patch.object(gui_excel, "combine_files")
    @patch.object(gui_excel, "kis_flow_files", return_value=({"외국인": Path("fake-kis")}, ""))
    def test_analyze_ai_review_uses_asof_and_emits_done(
        self, _kis, combine, universe_codes, prices, _warnings, write_report, review,
    ):
        from datetime import date

        merged = pd.DataFrame([{"종목명": "A", "수급 조건": "통과"}])
        combine.return_value = merged
        universe = pd.DataFrame([{"종목명": "A", "시가총액(원)": 0, "수급 조건": "통과"}])
        universe_codes.return_value = (universe, {}, [])
        prices.return_value = (
            universe.assign(**{"수급 조건": "통과", "종목코드": "000001"}),
            pd.DataFrame(columns=["종목명"]), {},
        )
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "추천종목_2026-11-20기준.xlsx"
            write_report.return_value = output
            app = gui_excel.App.__new__(gui_excel.App)
            app.events = queue.Queue()
            app.mode = (None, gui_excel.DEFAULT_STRATEGY)
            app._engine_name = lambda _label: None

            app.analyze(
                files={"외국인": Path("input")}, months=1, api_key="", year=2025,
                report_code="사업보고서", as_of=date(2026, 11, 20),
                result_dir=None, ai_options=("Codex", "GPT-6 Luna"),
            )

            self.assertFalse(any(event[0] == "error" for event in app.events.queue), list(app.events.queue))
            review.assert_called_once()
            self.assertEqual(review.call_args.args, (output, ("Codex", "GPT-6 Luna"), date(2026, 11, 20), None))
            self.assertIn("progress", review.call_args.kwargs)
            events = list(app.events.queue)
            self.assertEqual(events[-1][0], "done")
            self.assertEqual(events[-1][-1], "AI 검토 시트를 추가했습니다.")

    def test_ui_provider_switch_and_readonly_states(self):
        class Var:
            def __init__(self, value): self.value = value
            def get(self): return self.value
            def set(self, value): self.value = value
        class Widget:
            def __init__(self): self.options = {}
            def configure(self, **kwargs): self.options.update(kwargs)
        app = gui_excel.App.__new__(gui_excel.App)
        app.ai_review = Var(False)
        app.strategy = Var(gui_excel.DEFAULT_STRATEGY)
        app.ai_provider = Var("Codex")
        app.ai_model = Var("GPT-6 Luna")
        app.ai_provider_box, app.ai_model_box, app.ai_review_check = Widget(), Widget(), Widget()
        app._update_ai_controls()
        self.assertEqual(app.ai_provider_box.options["state"], "disabled")
        app.ai_review.set(True)
        app._update_ai_controls()
        self.assertEqual(app.ai_model_box.options["state"], "readonly")
        app.ai_provider.set("Claude Code")
        app._ai_provider_changed()
        self.assertEqual(app.ai_model_box.options["values"], tuple(ai_review.MODELS["Claude Code"]))
        self.assertEqual(app.ai_model.get(), "Haiku")
        app.strategy.set("custom")
        app._update_ai_controls()
        self.assertEqual(app.ai_provider_box.options["state"], "readonly")
        self.assertEqual(app.ai_model_box.options["state"], "readonly")
        self.assertEqual(app.ai_review_check.options["state"], "normal")

    @patch.object(ai_review, "_auth")
    @patch.object(ai_review, "_run", side_effect=ai_review.ReviewError("CLI 인증·실행 실패"))
    @patch.object(ai_review, "cli_path", return_value="codex.exe")
    def test_cli_failure_is_reportable(self, _cli, _run, _auth):
        with self.assertRaisesRegex(ai_review.ReviewError, "CLI 인증·실행 실패"):
            ai_review.review_rows([{"종목명": "A", "종목코드": "005930", "ROE": 1}], "Codex", "gpt-6-luna")

    @patch.object(ai_review, "review_rows", return_value=[{"종목코드": "005930", "AI 검토": "주의", "검토 이유": "검토", "근거": "ROE"}])
    def test_append_isolated_sheet_preserves_original(self, _review):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "sample.xlsx"
            original = pd.DataFrame([{"종목명": "삼성전자", "종목코드": "005930", "가격": 70000}])
            original.to_excel(path, sheet_name="v9 가치 추천", index=False)
            ai_review.append_review_sheet(path, original, "Codex", "gpt-6-luna")
            with pd.ExcelFile(path) as book:
                self.assertIn("AI 검토", book.sheet_names)
            actual = pd.read_excel(path, sheet_name="v9 가치 추천", dtype={"종목코드": str})
            self.assertEqual(actual.to_dict(orient="records"), original.to_dict(orient="records"))


if __name__ == "__main__":
    unittest.main()
