import json
import subprocess
import tempfile
import unittest
import queue
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from openpyxl import Workbook

from smartmoney import ai_review
from smartmoney import gui_excel


class ReviewTests(unittest.TestCase):
    def setUp(self):
        ai_review._CACHE.clear()

    @staticmethod
    def _stock(ops=(100, 100, 100), *, net=40, cash=30, owner=5, margins=(10, 10, 10),
               roe=12, debt=80, net_cash=20):
        years = (2023, 2024, 2025)
        annual = []
        for year, op, margin in zip(years, ops, margins):
            annual.append({"사업연도": year, f"{year} 영업이익(억원)": op,
                           f"{year} 순이익(억원)": net, f"{year} 영업활동현금흐름(억원)": cash,
                           f"{year} 오너어닝(억원)": owner, f"{year} 영업이익률(%)": margin,
                           f"{year} ROE(%)": roe})
        return {"facts": {"부채비율(%)": debt, "순현금(억원)": net_cash,
                          "최근 ROE(연간, %)": roe, "10년 평균 ROE(%)": 12},
                "annual_financials": annual}

    def test_numeric_rule_boundaries(self):
        def ids(stock):
            return [rule["id"] for rule in ai_review.compute_verdict(stock)["rules"]]

        self.assertIn("R1", ids(self._stock(ops=(100, 100, 70))))
        self.assertIn("O1", ids(self._stock(ops=(100, 100, 71))))
        self.assertNotIn("O1", ids(self._stock()))
        self.assertIn("R2", ids(self._stock(ops=(120, 110, 100))))
        self.assertIn("R3", ids(self._stock(ops=(100, 100, 0))))
        self.assertNotIn("R3", ids(self._stock()))
        self.assertNotIn("R4", ids(self._stock(net=40, cash=20)))
        self.assertIn("R4", ids(self._stock(net=40, cash=19.9)))
        self.assertNotIn("R5", ids(self._stock(owner=0)))
        self.assertIn("R5", ids(self._stock(owner=-0.1)))
        self.assertNotIn("R6", ids(self._stock(debt=200, net_cash=-1)))
        self.assertIn("R6", ids(self._stock(debt=200.1, net_cash=-1)))
        self.assertNotIn("O2", ids(self._stock(margins=(10, 10, 7))))
        self.assertIn("O2", ids(self._stock(margins=(10, 10, 6.9))))
        self.assertNotIn("O3", ids(self._stock(roe=12)))
        self.assertIn("O3", ids(self._stock(roe=11)))
        for debt, expected in ((99.9, False), (100, True), (200, True), (200.1, False)):
            self.assertEqual("O4" in ids(self._stock(debt=debt)), expected)

    def test_insufficient_data_conditions(self):
        stock = self._stock()
        stock["annual_financials"] = stock["annual_financials"][:2]
        self.assertEqual(ai_review.compute_verdict(stock)["status"], "자료 부족")
        stock = self._stock()
        stock["annual_financials"][-2]["2024 영업이익(억원)"] = None
        stock["annual_financials"][-1]["2025 영업이익(억원)"] = None
        self.assertEqual(ai_review.compute_verdict(stock)["status"], "자료 부족")

    def test_ai_status_cannot_override_numeric_verdict(self):
        stock = self._stock(ops=(120, 110, 70))
        stock.update({"code": "005930", "name": "A"})
        item = {"status": "통과", "summary": "설명", "findings": [
            {"area": area, "status": "양호", "reason": "설명", "evidence": ["2025 영업이익(억원)"]}
            for area in ai_review.REVIEW_AREAS]}
        result = ai_review._validate_review_item(item, stock)
        self.assertEqual(result["AI 검토"], "주의")
        self.assertEqual(result["상세 검토"][0]["항목 판정"], "주의")

    def test_ai_failure_keeps_numeric_verdict_and_basis(self):
        result = ai_review._insufficient_review({"종목명": "A", "종목코드": "005930",
            "검토용 연도별 재무": self._stock(ops=(120, 110, 70))["annual_financials"],
            "검토용 추가 사실": {"부채비율(%)": 80, "순현금(억원)": 20,
                                "최근 ROE(연간, %)": 12, "10년 평균 ROE(%)": 12}}, "오류")
        self.assertEqual(result["AI 검토"], "주의")
        self.assertIn("R1", result["판정 근거"])
        self.assertEqual(result["검토 이유"], "AI 설명 없음")
        self.assertEqual(result["상세 검토"][0]["항목 판정"], "주의")

    def test_ai_failure_writes_numeric_verdict_to_workbook(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "failed.xlsx"
            stock = self._stock(ops=(120, 110, 70))
            source = pd.DataFrame([{"종목명": "A", "종목코드": "005930",
                "검토용 연도별 재무": stock["annual_financials"],
                "검토용 추가 사실": stock["facts"]}])
            source.to_excel(path, sheet_name="v9 가치 추천", index=False)
            ai_review.append_review_sheet(path, source, "Codex", "gpt-6-luna", failure_reason="호출 실패")
            summary = pd.read_excel(path, sheet_name="AI 검토", header=1)
            details = pd.read_excel(path, sheet_name="AI 검토 상세", header=1)
            self.assertEqual(summary.loc[0, "판정"], "주의")
            self.assertIn("R1", summary.loc[0, "판정 근거"])
            self.assertEqual(summary.loc[0, "요약"], "AI 설명 없음")
            self.assertEqual(details.loc[0, "판정"], "주의")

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
            result = pd.read_excel(path, sheet_name="AI 검토", header=1, dtype={"코드": str})
            self.assertEqual(result["코드"].tolist(), ["000001", "000002", "000003", "000004"])
            self.assertEqual(result["판정"].tolist(), ["통과", "통과", "통과", "자료 부족"])

    @patch.object(ai_review, "_auth")
    @patch.object(ai_review, "_run")
    @patch.object(ai_review, "cli_path", return_value="codex.exe")
    def test_valid_review_cache_and_formula_sanitizing(self, _cli, run, _auth):
        run.side_effect = self._mock_run
        rows = [{"추천순위": 1, "종목명": "삼성전자", "종목코드": "005930", "ROE": 12}]
        result = ai_review.review_rows(rows, "Codex", "gpt-6-luna")
        self.assertEqual(result[0]["AI 검토"], "자료 부족")
        run.reset_mock()
        self.assertEqual(ai_review.review_rows(rows, "Codex", "gpt-6-luna"), result)
        run.assert_not_called()
        self.assertEqual(ai_review._safe("=1+1"), "'=1+1")

    @patch.object(ai_review, "_auth")
    @patch.object(ai_review, "_run")
    @patch.object(ai_review, "cli_path", return_value="codex.exe")
    def test_review_inputs_round_and_evidence_uses_same_values(self, _cli, run, _auth):
        refs = ["부채비율(%)", "순현금(억원)", "2025 영업이익(억원)", "2025 영업이익률(%)", "PER(배)"]
        def respond(args, **kwargs):
            item = {"code": "005930", "status": "통과", "summary": "큰 이상 없음", "positive": "현금흐름 양호",
                    "risks": "추가 확인", "advice": "다음 분기 이익 확인",
                    "findings": [{"area": area, "status": "관찰", "reason": "제공값 확인", "evidence": [refs[i]]}
                                 for i, area in enumerate(ai_review.REVIEW_AREAS)]}
            Path(args[args.index("--output-last-message") + 1]).write_text(json.dumps([item], ensure_ascii=False), encoding="utf-8")
            return ""
        run.side_effect = respond
        row = {"종목명": "삼성전자", "종목코드": "005930", "기준일": "2026-11-18", "재무제표 기준": "연결",
               "부채비율(%)": 15.118604, "순현금(억원)": 202.181014, "PER(배)": 8.146,
               "검토용 연도별 재무": [{"사업연도": 2025, "2025 영업이익(억원)": 496.487, "2025 영업이익률(%)": 17.1714}]}
        result = ai_review.review_rows([row], "Codex", "gpt-6-luna")[0]
        prompt = run.call_args.kwargs["input_text"]
        self.assertLessEqual(len(prompt), ai_review.MAX_PROMPT_CHARS)
        self.assertIn('"부채비율(%)": 15.1', prompt)
        self.assertIn('"순현금(억원)": 202', prompt)
        self.assertIn('"2025 영업이익(억원)": 496', prompt)
        self.assertIn('"2025 영업이익률(%)": 17.2', prompt)
        self.assertIn('"PER(배)": 8.1', prompt)
        self.assertEqual(result["상세 검토"][0]["근거"], "부채비율 15.1%")
        self.assertEqual(result["상세 검토"][1]["근거"], "순현금 202억원")
        self.assertEqual(result["상세 검토"][2]["근거"], "2025 영업이익 496억원")
        self.assertEqual(result["상세 검토"][3]["근거"], "2025 영업이익률 17.2%")
        self.assertEqual(result["상세 검토"][4]["근거"], "PER 8.1배")
        self.assertNotIn("기준일", result["근거"])
        self.assertNotIn("재무제표 기준", result["근거"])
        self.assertEqual(ai_review._round_review_value("오너어닝(억원)", 9.84), 9.8)
        self.assertEqual(ai_review._evidence_label_value("매출(억원)", 12345), "매출 12,345억원")

    def test_adaptive_heights_grouped_details_and_idempotent_main_columns(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "formatted.xlsx"
            source = pd.DataFrame([
                {"추천순위": 1, "종목명": "짧은 회사", "종목코드": "000001", "실적 경고": "없음", "원래 값": "유지"},
                {"추천순위": 2, "종목명": "긴 회사", "종목코드": "000002", "실적 경고": "있음", "원래 값": "유지2"},
            ])
            source.to_excel(path, sheet_name="v9 가치 추천", index=False)
            details = []
            for code, name, rank, reason in (
                ("000001", "짧은 회사", 1, "확인"),
                ("000002", "긴 회사", 2, "영업이익과 현금흐름의 최근 변화 및 재무 안정성을 다음 공시에서 자세히 확인해야 합니다." * 3),
            ):
                details.append({"종목코드": code, "AI 검토": "통과", "검토 이유": reason, "긍정 요인": "", "위험·확인 사항": "",
                                "다음 점검 조언": "", "근거": "", "상세 검토": [
                                    {"검토 영역": area, "항목 판정": "관찰", "분석": reason, "근거": "ROE 12.3%"}
                                    for area in ai_review.REVIEW_AREAS]})
            with patch.object(ai_review, "review_rows", return_value=details):
                ai_review.append_review_sheet(path, source, "Codex", "gpt-6-luna")
                ai_review.append_review_sheet(path, source, "Codex", "gpt-6-luna")
            from openpyxl import load_workbook
            wb = load_workbook(path, data_only=True)
            try:
                detail = wb["AI 검토 상세"]
                names = [detail.cell(row, 2).value for row in range(3, detail.max_row + 1)]
                codes = [detail.cell(row, 3).value for row in range(3, detail.max_row + 1)]
                self.assertEqual(names.count("짧은 회사"), 1)
                self.assertEqual(names.count("긴 회사"), 1)
                self.assertEqual(codes.count("000001"), 1)
                ranks = [detail.cell(row, 1).value for row in range(3, detail.max_row + 1)]
                self.assertEqual(ranks.count(1), 1)
                self.assertLess(detail.row_dimensions[3].height, 120)
                self.assertGreater(detail.row_dimensions[8].height, detail.row_dimensions[3].height)
                self.assertEqual(detail.cell(3, 5).fill.fgColor.rgb[-6:], "DDEBF7")
            finally:
                wb.close()
            main = wb["v9 가치 추천"]
            headers = [main.cell(1, col).value for col in range(1, main.max_column + 1)]
            self.assertEqual(headers.count("AI 판정"), 1)
            self.assertEqual(headers.count("AI 한줄"), 1)
            self.assertEqual(headers[-3:], ["원래 값", "AI 판정", "AI 한줄"])
            self.assertEqual([main.cell(row, 1).value for row in (2, 3)], [1, 2])
            self.assertEqual([main.cell(row, 2).value for row in (2, 3)], ["짧은 회사", "긴 회사"])
            self.assertEqual([main.cell(row, 4).value for row in (2, 3)], ["없음", "있음"])
            self.assertEqual([main.cell(row, 5).value for row in (2, 3)], ["유지", "유지2"])
            self.assertEqual(main.cell(2, headers.index("AI 판정") + 1).fill.fgColor.rgb[-6:], "E2F0D9")
            review = wb["AI 검토"]
            self.assertEqual(review.freeze_panes, "A3")
            self.assertEqual([review.cell(2, col).value for col in range(4, 11)],
                             ["판정", "판정 근거", "요약", "좋은 점", "걱정되는 점", "다음에 볼 것", "근거"])
            self.assertIn("Codex · gpt-6-luna", review.cell(1, 1).value)
            wb.close()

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
        self.assertEqual(ai_review.MODELS["Claude Code"]["Haiku 5.5"], "claude-haiku-5-5")
        self.assertEqual(ai_review.ai_file_suffix("Codex", "gpt-6-luna"), "_AI-gpt-6-luna")
        self.assertEqual(ai_review.ai_file_suffix("Claude Code", "haiku"), "_AI-claude-haiku")
        self.assertEqual(ai_review.ai_file_suffix("Claude Code", "claude-haiku-5-5"), "_AI-claude-haiku-5-5")
        with self.assertRaises(ai_review.ReviewError):
            ai_review.review_rows([], "Claude Code", "gpt-6-luna")

    def test_ai_filename_keeps_recommendation_day_readable(self):
        self.assertEqual(
            gui_excel.result_day(Path("추천종목_2026-11-18기준_AI-gpt-6-luna.xlsx")),
            "20261118",
        )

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
            result = pd.read_excel(path, sheet_name="AI 검토", header=1)
            self.assertEqual(result.iloc[0]["판정"], "자료 부족")
            self.assertEqual(result.iloc[1]["판정"], "자료 부족")
            self.assertIn("033270", " ".join(failure_notes))
            self.assertIn("009970", " ".join(failure_notes))
            preserved = pd.read_excel(path, sheet_name="v9 가치 추천", dtype={"종목코드": str})
            pd.testing.assert_frame_equal(preserved[source.columns], source.astype({"종목코드": str}))
            self.assertEqual(list(Path(temp).glob("*.xlsx")), [path])

    @patch.object(ai_review, "append_review_sheet", return_value=[])
    def test_post_save_review_uses_direct_options_and_asof(self, append):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v9.xlsx"
            pd.DataFrame([{"추천순위": 1, "종목명": "A", "종목코드": "033270", "ROE(%)": 12}]).to_excel(
                path, sheet_name="v9 가치 추천", index=False)
            note, renamed = gui_excel.post_save_ai_review(path, ("Codex", "GPT-6 Luna"), pd.Timestamp("2026-11-20").date(), None)
            self.assertEqual(note, "AI 검토 시트를 추가했습니다.")
            self.assertEqual(renamed.name, "v9_AI-gpt-6-luna.xlsx")
            self.assertTrue(renamed.exists())
            self.assertFalse(path.exists())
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
            note, renamed = gui_excel.post_save_ai_review(
                path, ("Codex", "GPT-6 Luna"), pd.Timestamp("2026-11-20").date(), None,
            )
            self.assertEqual(note, "AI 검토 시트를 추가했습니다.")
            with pd.ExcelFile(renamed) as book:
                self.assertEqual(book.sheet_names, ["v9 가치 추천", "AI 검토", "AI 검토 상세"])
            self.assertFalse(path.exists())

    @patch.object(ai_review, "review_rows", return_value=[{
        "종목코드": "033270", "AI 검토": "통과", "검토 이유": "근거 확인",
        "긍정 요인": "", "위험·확인 사항": "", "다음 점검 조언": "", "근거": "", "상세 검토": [],
    }])
    def test_ai_rename_replaces_existing_model_filename(self, _review):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v9.xlsx"
            target = Path(temp) / "v9_AI-gpt-6-luna.xlsx"
            pd.DataFrame([{"종목명": "A", "종목코드": "033270"}]).to_excel(path, sheet_name="v9 가치 추천", index=False)
            target.write_text("old", encoding="utf-8")
            note, renamed = gui_excel.post_save_ai_review(
                path, ("Codex", "GPT-6 Luna"), pd.Timestamp("2026-11-20").date(), None,
            )
            self.assertEqual(renamed, target)
            self.assertEqual(note, "AI 검토 시트를 추가했습니다.")
            self.assertFalse(path.exists())
            with pd.ExcelFile(target) as workbook:
                self.assertIn("AI 검토", workbook.sheet_names)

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
            result = pd.read_excel(path, sheet_name="AI 검토", header=1)
            self.assertEqual(result.iloc[0]["판정"], "자료 부족")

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
                note, renamed = gui_excel.post_save_ai_review(
                    path, ("Codex", "GPT-6 Luna"), pd.Timestamp("2026-11-20").date(), None,
                )
            self.assertIn("엑셀 파일을 닫고 다시 실행", note)
            self.assertNotIn("파일 이름에 AI 모델을 붙이지 못했습니다", note)
            self.assertEqual(renamed, path)
            log_error.assert_called_once()
            self.assertIn("엑셀 파일을 닫고 다시 실행", str(log_error.call_args.args[1]))

    @patch.object(gui_excel, "log_error")
    @patch.object(ai_review, "append_review_sheet", side_effect=PermissionError("locked"))
    def test_sheet_save_permission_error_keeps_original_filename(self, _append, log_error):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v9.xlsx"
            pd.DataFrame([{"종목명": "A", "종목코드": "033270"}]).to_excel(
                path, sheet_name="v9 가치 추천", index=False,
            )
            note, returned = gui_excel.post_save_ai_review(
                path, ("Codex", "GPT-6 Luna"), pd.Timestamp("2026-11-20").date(), None,
            )
            self.assertIn("저장하지 못했습니다", note)
            self.assertEqual(returned, path)
            self.assertTrue(path.exists())
            self.assertFalse((Path(temp) / "v9_AI-gpt-6-luna.xlsx").exists())
            log_error.assert_called_once()

    @patch.object(gui_excel, "log_error")
    @patch.object(gui_excel.os, "replace", side_effect=PermissionError("locked"))
    @patch.object(ai_review, "append_review_sheet", return_value=[])
    def test_rename_permission_error_has_model_filename_message(self, _append, _replace, log_error):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "v9.xlsx"
            pd.DataFrame([{"종목명": "A", "종목코드": "033270"}]).to_excel(
                path, sheet_name="v9 가치 추천", index=False,
            )
            note, returned = gui_excel.post_save_ai_review(
                path, ("Codex", "GPT-6 Luna"), pd.Timestamp("2026-11-20").date(), None,
            )
            self.assertIn("파일 이름에 AI 모델을 붙이지 못했습니다", note)
            self.assertNotIn("저장하지 못했습니다", note)
            self.assertEqual(returned, path)
            log_error.assert_called_once()

    @patch.object(gui_excel, "post_save_ai_review", return_value=("AI 검토 시트를 추가했습니다.", Path("renamed.xlsx")))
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
            renamed_output = output.with_name("추천종목_2026-11-20기준_AI-gpt-6-luna.xlsx")
            review.return_value = ("AI 검토 시트를 추가했습니다.", renamed_output)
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
            self.assertEqual(events[-1][1], str(renamed_output.resolve()))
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
        self.assertEqual(app.ai_model.get(), "Haiku 5.5")
        app.strategy.set("custom")
        app._update_ai_controls()
        self.assertEqual(app.ai_provider_box.options["state"], "readonly")
        self.assertEqual(app.ai_model_box.options["state"], "readonly")
        self.assertEqual(app.ai_review_check.options["state"], "normal")

    def test_stale_model_label_falls_back_to_provider_default(self):
        class Var:
            def __init__(self, value): self.value = value
            def get(self): return self.value
            def set(self, value): self.value = value
        app = gui_excel.App.__new__(gui_excel.App)
        app.ai_review = Var(True)
        app.ai_provider = Var("Claude Code")
        app.ai_model = Var("Haiku")
        app.ai_provider_confirmed = {"Claude Code"}
        with patch("smartmoney.gui_excel.messagebox.askyesno", return_value=True):
            self.assertEqual(app._ai_options_for_action("추천"), ("Claude Code", "Haiku 5.5"))
        self.assertEqual(app.ai_model.get(), "Haiku 5.5")

    def test_recommendation_sheet_style_uses_wide_korean_and_compact_rows(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["순위", "종목명", "상승률(%)", "1차 매도가까지(%)", "PER(배)"])
        sheet.append([1, "가나다라마", 12.345, 85.8457644613621, 8.1])
        sheet.append([2, "삼성전자", 8.5, 34.5, 12.3])
        gui_excel._style_sheet(sheet, None, {})
        self.assertEqual(sheet[2][3].number_format, "0.0")
        self.assertGreaterEqual(sheet.column_dimensions["B"].width, len("가나다라마") * 2 + 3)
        self.assertEqual(sheet.row_dimensions[2].height, 18)
        self.assertEqual(sheet.freeze_panes, "C2")
        workbook.close()

    def test_ai_columns_stay_single_line_on_recommendation_sheet(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "v9 가치 추천"
        sheet.append(["순위", "종목명", "종목코드", "실적 경고"])
        sheet.append([1, "가나다", "000001", "긴 실적 경고" * 30])
        gui_excel._style_sheet(sheet, None, {})
        summary = pd.DataFrame([{"코드": "000001", "판정": "통과", "요약": "긴 AI 요약" * 30}])
        ai_review._write_main_review_columns(workbook, summary)
        self.assertFalse(sheet.cell(2, 5).alignment.wrap_text)
        self.assertFalse(sheet.cell(2, 6).alignment.wrap_text)
        self.assertEqual(sheet.row_dimensions[2].height, 18)
        self.assertFalse(sheet.cell(2, 4).alignment.wrap_text)
        workbook.close()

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
            pd.testing.assert_frame_equal(actual.drop(columns=["AI 판정", "AI 한줄"]), original.astype({"종목코드": str}))


if __name__ == "__main__":
    unittest.main()
