"""Optional, subscription-authenticated CLI review for the friendly v9 workbook."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from numbers import Number
from pathlib import Path

import pandas as pd

PROVIDERS = ("Codex", "Claude Code")
MODELS = {
    "Codex": {"GPT-6 Luna": "gpt-6-luna", "GPT-5.6 Luna": "gpt-5.6-luna", "GPT-6.1 Terra": "gpt-6.1-terra", "GPT-6.2 Sol": "gpt-6.2-sol"},
    "Claude Code": {"Haiku": "haiku", "Sonnet": "sonnet", "Opus": "opus"},
}
_CACHE: dict[tuple[str, str, str], list[dict]] = {}
TIMEOUT_SECONDS = 150
REVIEW_BATCH_SIZE = 3
MAX_OUTPUT_CHARS = 50000
MAX_PROMPT_CHARS = 40000
REVIEW_AREAS = (
    "매출·영업이익 흐름", "수익성·현금흐름", "재무 안정성", "가치 산정 점검", "자료 범위·한계",
)


class ReviewError(RuntimeError):
    pass


def clean_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        upper = key.upper()
        if (upper.startswith(("OPENAI_", "ANTHROPIC_", "CLAUDE_CODE_USE_"))
                or upper in {"CLAUDE_API_KEY", "CLAUDE_CODE_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_BASE_URL",
                             "CODEX_ACCESS_TOKEN", "CODEX_API_KEY", "CODEX_BASE_URL", "AWS_BEARER_TOKEN_BEDROCK",
                             "GOOGLE_API_KEY", "GOOGLE_GEMINI_BASE_URL"}):
            env.pop(key, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["LANG"] = "en_US.UTF-8"
    return env


def cli_path(provider: str) -> str:
    candidates = ("codex.exe", "codex") if provider == "Codex" else ("claude.exe", "claude")
    path = next((shutil.which(name) for name in candidates if shutil.which(name)), None)
    if not path:
        raise ReviewError("설치된 CLI를 찾을 수 없습니다")
    return path


def _run(args: list[str], *, input_text: str = "", timeout: int = TIMEOUT_SECONDS, include_stderr: bool = False) -> str:
    with tempfile.TemporaryDirectory(prefix="sm-ai-review-") as work:
        try:
            completed = subprocess.run(args, input=input_text, text=True, encoding="utf-8", errors="replace",
                capture_output=True, timeout=timeout, cwd=work, env=clean_env(), shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            raise ReviewError(f"CLI 시간이 초과됐습니다 ({timeout}초)") from exc
        if completed.returncode:
            raise ReviewError("CLI 인증·실행 실패")
        output = completed.stdout + ("\n" + completed.stderr if include_stderr else "")
        if len(output) > MAX_OUTPUT_CHARS:
            raise ReviewError("CLI 응답이 너무 큽니다")
        return output


def _auth(provider: str, executable: str) -> None:
    command = [executable, "login", "status"] if provider == "Codex" else [executable, "auth", "status", "--json"]
    output = _run(command, timeout=15, include_stderr=(provider == "Codex"))
    if provider == "Codex":
        lines = [line.strip() for line in output.splitlines()]
        api_markers = ("api key", "api token", "api provider")
        if (not any(line == "Logged in using ChatGPT" for line in lines)
                or any(any(marker in line.lower() for marker in api_markers) for line in lines)):
            raise ReviewError("ChatGPT 구독 로그인이 확인되지 않았습니다")
    else:
        try:
            data = json.loads(output)
        except ValueError as exc:
            raise ReviewError("Claude 인증 상태를 읽지 못했습니다") from exc
        if not (data.get("loggedIn") is True and data.get("authMethod") == "claude.ai"
                and data.get("apiProvider") == "firstParty" and data.get("subscriptionType")):
            raise ReviewError("Claude.ai 구독 로그인이 확인되지 않았습니다")


def _clean_text(value, limit: int = 350) -> str:
    text = "" if value is None else str(value)
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text).strip()
    return text[:limit]


def _safe(value, limit: int = 350) -> str:
    text = _clean_text(value, limit)
    if text.startswith(("=", "+", "-", "@", "\t", "\r")):
        text = "'" + text
    return text


def review_rows(rows: list[dict], provider: str, model: str) -> list[dict]:
    """Review supplied financial history and validate every finding against supplied evidence."""
    if provider not in MODELS or model not in MODELS[provider].values():
        raise ReviewError("선택한 제공자·모델이 올바르지 않습니다")
    stocks = []
    for row in rows:
        name, code = str(row.get("종목명", "")), _normalize_code(row.get("종목코드")) or ""
        if not re.fullmatch(r"\d{6}", code):
            raise ReviewError("종목코드를 검증하지 못했습니다")
        facts = {k: _clean_text(v, 120) for k, v in row.items()
                 if k in PUBLIC_FACTS and v is not None and not (isinstance(v, Number) and not math.isfinite(float(v)))}
        extra_facts = row.get("검토용 추가 사실", {})
        if isinstance(extra_facts, dict):
            facts.update({str(k): _clean_text(v, 160) for k, v in extra_facts.items() if v is not None})
        annual = row.get("검토용 연도별 재무", [])
        annual_data = []
        if isinstance(annual, list):
            for year_row in annual[-6:]:
                if not isinstance(year_row, dict):
                    continue
                clean = {str(k): _clean_text(v, 80) for k, v in year_row.items() if v is not None}
                if clean:
                    annual_data.append(clean)
        stocks.append({"name": _safe(name), "code": code, "facts": facts, "annual_financials": annual_data})
    if not stocks:
        return []
    if len(stocks) > REVIEW_BATCH_SIZE:
        raise ReviewError(f"AI 한 번 검토 가능한 종목 수({REVIEW_BATCH_SIZE})를 넘었습니다")
    allowed = {stock["code"] for stock in stocks}
    prompt = (
        "당신은 추천 순위를 정하는 역할이 아니라, 아래에 제공된 공개 재무 숫자만 독립적으로 점검하는 검수자입니다. "
        "외부 지식·뉴스·추측은 쓰지 말고 매수·매도 의견이나 목표주가를 제안하지 마세요. 날짜와 재무제표 기준을 먼저 고려하세요. "
        "각 종목에 대해 다음 5개 영역을 모두 검토하세요: " + " / ".join(REVIEW_AREAS) + ". "
        "연도별 자료는 최근 흐름을 비교하고, 단일 연도 급증·급락은 사실과 해석을 구분하세요. "
        "매출·영업이익의 방향, 영업이익률과 순이익 대비 영업현금흐름·오너어닝의 차이, 부채·순현금, "
        "주어진 PER·가치 산정 입력과 최근 이익 흐름의 불일치 가능성을 점검하세요. 자료가 없으면 추정하지 말고 자료 부족으로 표시하세요. "
        "응답은 간결하게 작성하세요: summary는 1문장, positive·risks·advice는 각각 1문장, "
        "각 finding의 reason은 수치나 변화 방향을 포함한 한 문장(최대 45자)으로 제한하세요. "
        "근거는 입력에 있는 정확한 필드명(연도 접두사 포함) 중 핵심 1~2개만 나열하세요. "
        "advice는 다음 실적에서 확인할 지표 한 가지로 제한하고 매수·매도·보유 행동은 권하지 마세요. "
        "종합 status는 통과|주의|자료 부족 중 하나입니다. 통과는 제공 자료에서 큰 이상을 찾지 못했다는 뜻이지 투자 승인이나 추천이 아닙니다. "
        "주의는 확인할 재무 이상이나 숫자 간 불일치가 있을 때 사용하세요. 핵심 영역 두 개 이상이 판단 불가면 종합 자료 부족으로 하세요. "
        "반드시 아래 구조의 JSON 배열만 반환하세요(코드 펜스 없이). 모든 종목에 5개 finding을 영역 순서대로 하나씩 포함하세요: "
        '{"code":"6 digits","status":"통과|주의|자료 부족","summary":"핵심 판단 2~4문장",'
        '"positive":"수치로 뒷받침되는 긍정 요인", "risks":"확인할 위험 또는 확인되지 않은 점",'
        '"advice":"다음 공시에서 확인할 구체 지표",'
        '"findings":[{"area":"정해진 영역명","status":"양호|관찰|주의|자료 부족",'
        '"reason":"구체적인 근거를 든 설명", "evidence":["정확한 제공 필드명"]}]}. Data: '
        + json.dumps(stocks, ensure_ascii=False)
    )
    if len(prompt) > MAX_PROMPT_CHARS:
        raise ReviewError("검토 자료가 너무 큽니다")
    digest = hashlib.sha256(json.dumps(stocks, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    key = (digest, provider, model)
    if key not in _CACHE:
        executable = cli_path(provider)
        _auth(provider, executable)
        with tempfile.TemporaryDirectory(prefix="sm-ai-output-") as temp:
            result_path = Path(temp) / "result.txt"
            if provider == "Codex":
                args = [executable, "-a", "never", "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                    "--color", "never", "-s", "read-only", "-m", model, "-c", "model_reasoning_effort=low",
                    "--disable", "shell_tool", "--disable", "plugins", "-c", "web_search=disabled",
                    "--output-last-message", str(result_path), "-"]
                _run(args, input_text=prompt)
                raw = result_path.read_text(encoding="utf-8")
            else:
                args = [executable, "--print", "--output-format", "json", "--max-turns", "1", "--tools", "",
                    "--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                    "--disable-slash-commands", "--no-session-persistence", "--model", model, "--effort", "low"]
                raw = _run(args, input_text=prompt)
                try:
                    envelope = json.loads(raw)
                    raw = envelope.get("result", "") if isinstance(envelope, dict) else ""
                except ValueError:
                    pass
        if len(raw) > MAX_OUTPUT_CHARS:
            raise ReviewError("AI 응답이 너무 큽니다")
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise ReviewError("AI 응답 형식을 읽지 못했습니다") from exc
        if not isinstance(parsed, list):
            raise ReviewError("AI 응답 종목 목록이 아닙니다")
        by_code: dict[str, dict] = {}
        duplicates: set[str] = set()
        for item in parsed:
            if not isinstance(item, dict):
                continue
            code = _normalize_code(item.get("code")) or ""
            if code not in allowed:
                continue
            if code in by_code:
                duplicates.add(code)
            else:
                by_code[code] = item
        validated = []
        for stock in stocks:
            code = stock["code"]
            if code in duplicates:
                validated.append(_insufficient_review(stock, "AI가 이 종목을 중복 응답했습니다"))
                continue
            item = by_code.get(code)
            if item is None:
                validated.append(_insufficient_review(stock, "AI 응답에서 이 종목을 누락했습니다"))
                continue
            validated.append(_validate_review_item(item, stock))
        _CACHE[key] = validated
    return [dict(row) for row in _CACHE[key]]


def _insufficient_review(stock: dict, reason: str) -> dict:
    note = _safe(reason, 500)
    code = stock.get("code", stock.get("종목코드"))
    if code is None:
        raise ReviewError("자료 부족 결과의 종목코드가 없습니다")
    return {
        "종목코드": code,
        "AI 검토": "자료 부족",
        "검토 이유": f"AI 응답을 검증하지 못해 이 종목의 조언을 만들지 못했습니다. {note}",
        "긍정 요인": "검증된 AI 응답이 없어 긍정 요인을 판단하지 않았습니다.",
        "위험·확인 사항": "이 종목의 AI 검토가 완료되지 않았습니다. 원자료와 다음 공시를 확인하세요.",
        "다음 점검 조언": "AI 조언이 생성되지 않았습니다. 재무제표 원문에서 매출·영업이익·현금흐름을 확인하세요.",
        "근거": "검증된 AI 근거 없음",
        "상세 검토": [{"검토 영역": area, "항목 판정": "자료 부족",
                        "분석": f"AI 검토 결과가 유효하지 않습니다. {note}", "근거": ""}
                       for area in REVIEW_AREAS],
    }


def _validate_review_item(item: dict, stock: dict) -> dict:
    code = stock["code"]
    status, findings = item.get("status"), item.get("findings")
    if status not in {"통과", "주의", "자료 부족"}:
        raise ReviewError("AI 응답의 종합 판정을 검증하지 못했습니다")
    source_values = dict(stock["facts"])
    for year_row in stock["annual_financials"]:
        source_values.update(year_row)
    source_fields = set(source_values)
    if not isinstance(findings, list) or len(findings) != len(REVIEW_AREAS):
        legacy_evidence = item.get("evidence")
        legacy_reason = _safe(item.get("reason", ""), 700)
        if findings is None and isinstance(legacy_evidence, list) and legacy_reason:
            if any(not isinstance(ref, str) or ref not in source_fields for ref in legacy_evidence):
                raise ReviewError("AI 검토에 제공하지 않은 근거가 있습니다")
            findings = [{"area": area, "status": "자료 부족", "reason":
                         "이전 형식 응답에는 이 영역의 세부 검토가 없습니다. " + legacy_reason,
                         "evidence": legacy_evidence} for area in REVIEW_AREAS]
        else:
            raise ReviewError("AI 응답의 세부 검토 영역이 맞지 않습니다")
    checked_findings, seen_areas, cited_fields = [], set(), []
    areas = set(REVIEW_AREAS)
    for finding in findings:
        if not isinstance(finding, dict):
            raise ReviewError("AI 세부 검토 형식이 잘못됐습니다")
        area, finding_status, evidence = finding.get("area"), finding.get("status"), finding.get("evidence")
        if (area not in areas or area in seen_areas
                or finding_status not in {"양호", "관찰", "주의", "자료 부족"}
                or not isinstance(evidence, list)):
            raise ReviewError("AI 세부 검토를 검증하지 못했습니다")
        if any(not isinstance(ref, str) or ref not in source_fields for ref in evidence):
            raise ReviewError("AI 검토에 제공하지 않은 근거가 있습니다")
        reason = _safe(finding.get("reason", ""), 700)
        if not reason:
            raise ReviewError("AI 세부 검토 사유가 비었습니다")
        if finding_status != "자료 부족" and not evidence:
            raise ReviewError("AI 세부 검토에 뒷받침 근거가 없습니다")
        seen_areas.add(area)
        cited_fields.extend(ref for ref in evidence if ref not in cited_fields)
        evidence_text = ", ".join(f"{ref}={source_values[ref]}" for ref in evidence)
        checked_findings.append({"검토 영역": area, "항목 판정": finding_status, "분석": reason,
                                 "근거": _safe(evidence_text, 1800)})
    if seen_areas != areas:
        raise ReviewError("AI 검토 영역이 누락됐습니다")
    summary = _safe(item.get("summary", item.get("reason", "")), 1200)
    if not summary:
        raise ReviewError("AI 응답 사유가 비었습니다")
    return {"종목코드": code, "AI 검토": status, "검토 이유": summary,
        "긍정 요인": _safe(item.get("positive", ""), 700) or "제공 자료에서 뚜렷한 긍정 요인을 특정하지 못했습니다.",
        "위험·확인 사항": _safe(item.get("risks", ""), 900) or "추가 확인 사항이 없다고 단정할 수 없습니다.",
        "다음 점검 조언": _safe(item.get("advice", ""), 700) or "다음 분기 매출·영업이익·현금흐름의 추이를 확인하세요.",
        "근거": _safe(", ".join(f"{ref}={source_values[ref]}" for ref in cited_fields), 4000),
        "상세 검토": checked_findings}


def append_review_sheet(
    output: Path, source, provider: str, model: str, *, failure_reason: str | None = None, progress=None,
) -> list[str]:
    """Append an executive review and an evidence-by-area detail sheet."""
    if not {"종목명", "종목코드"}.issubset(source.columns):
        raise ReviewError("v9 추천 자료가 없습니다")
    source = source.copy()
    source["종목코드"] = source["종목코드"].map(_normalize_code)
    if source["종목코드"].isna().any() or source["종목코드"].duplicated().any():
        raise ReviewError("종목코드가 비었거나 중복됐습니다")
    if "추천순위" not in source and "순위" in source:
        source["추천순위"] = source["순위"]
    source = source.sort_values("추천순위", kind="stable") if "추천순위" in source else source
    annual_data = {}
    if "검토용 연도별 재무" in source.columns:
        annual_data = dict(zip(source["종목코드"], source["검토용 연도별 재무"]))
    extra_facts = {}
    if "검토용 추가 사실" in source.columns:
        extra_facts = dict(zip(source["종목코드"], source["검토용 추가 사실"]))
    source = source[[c for c in source.columns if c in PUBLIC_FACTS or c in {"종목명", "종목코드", "추천순위"}]].copy()
    rows = source.to_dict(orient="records")
    for row in rows:
        row["검토용 연도별 재무"] = annual_data.get(row["종목코드"], [])
        row["검토용 추가 사실"] = extra_facts.get(row["종목코드"], {})
    if "추천순위" in source:
        leading = ["추천순위", "종목명", "종목코드"]
    else:
        leading = ["종목명", "종목코드"]
    completed: list[dict] = []
    failure_notes: list[str] = []

    def save_progress() -> None:
        review_frame = pd.DataFrame(completed).drop(columns="상세 검토", errors="ignore")
        if review_frame.empty:
            review_frame = pd.DataFrame(columns=["종목코드", "AI 검토", "검토 이유", "긍정 요인",
                                                 "위험·확인 사항", "다음 점검 조언", "근거"])
        summary = source[leading].merge(review_frame, on="종목코드", how="left", validate="one_to_one")
        summary.insert(len(leading), "제공자", provider)
        summary.insert(len(leading) + 1, "모델", model)
        details = []
        rank_by_code = dict(zip(source["종목코드"], source["추천순위"])) if "추천순위" in source else {}
        name_by_code = dict(zip(source["종목코드"], source["종목명"]))
        for item in completed:
            for finding in item.get("상세 검토", []):
                details.append({"추천순위": rank_by_code.get(item["종목코드"]),
                    "종목명": name_by_code.get(item["종목코드"]), "종목코드": item["종목코드"], **finding})
        detail_frame = pd.DataFrame(details, columns=["추천순위", "종목명", "종목코드", "검토 영역", "항목 판정", "분석", "근거"])
        _write_review_sheets(output, summary, detail_frame)

    batches = [rows[start:start + REVIEW_BATCH_SIZE] for start in range(0, len(rows), REVIEW_BATCH_SIZE)]
    if failure_reason:
        batches = []
        completed = [_insufficient_review({"code": row["종목코드"]}, failure_reason) for row in rows]
        failure_notes.extend(f"{row['종목코드']}: {failure_reason}" for row in rows)
        save_progress()
    else:
        report_progress = progress or (lambda _message: None)
        for index, batch in enumerate(batches, 1):
            label = f"AI 검토 {index}/{len(batches)} 묶음 ({len(batch)}종목)"
            report_progress(f"{label} — 응답을 기다리는 중...")
            systemic_error = None
            try:
                batch_review = review_rows(batch, provider, model)
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                batch_review = [_insufficient_review(row, reason) for row in batch]
                if any(marker in str(exc) for marker in (
                    "CLI 시간이 초과", "CLI 인증·실행 실패", "설치된 CLI를 찾을 수 없습니다",
                    "구독 로그인이 확인되지 않았습니다",
                )):
                    systemic_error = reason
            completed.extend(batch_review)
            failure_notes.extend(f"{item['종목코드']}: {item['검토 이유']}" for item in batch_review
                                 if item["검토 이유"].startswith("AI 응답을 검증하지 못해"))
            save_progress()
            report_progress(f"{label} 저장 완료 ({len(completed)}/{len(rows)}종목)")
            if systemic_error:
                for remaining in batches[index:]:
                    reason = f"앞선 묶음의 CLI 오류로 호출을 중단했습니다: {systemic_error}"
                    remaining_review = [_insufficient_review(row, reason) for row in remaining]
                    completed.extend(remaining_review)
                    failure_notes.extend(f"{item['종목코드']}: {item['검토 이유']}" for item in remaining_review)
                save_progress()
                report_progress("CLI 오류가 반복될 수 있어 남은 묶음 호출을 중단하고 상태를 저장했습니다.")
                break
    return failure_notes


def _write_review_sheets(output: Path, summary, detail_frame) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=f".{output.stem}-", suffix=".xlsx", dir=output.parent)
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        shutil.copy2(output, temp_path)
        with pd.ExcelWriter(temp_path, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
            summary.to_excel(writer, sheet_name="AI 검토", index=False)
            detail_frame.to_excel(writer, sheet_name="AI 검토 상세", index=False)
            for sheet_name, widths in (
                ("AI 검토", {"A": 11, "B": 22, "C": 12, "D": 16, "E": 22, "F": 14, "G": 65, "H": 48, "I": 52, "J": 55, "K": 65}),
                ("AI 검토 상세", {"A": 11, "B": 22, "C": 12, "D": 22, "E": 14, "F": 74, "G": 55}),
            ):
                sheet = writer.sheets[sheet_name]
                sheet.freeze_panes = "A2"
                sheet.auto_filter.ref = sheet.dimensions
                for column, width in widths.items():
                    sheet.column_dimensions[column].width = width
                from openpyxl.styles import Alignment
                for row in sheet.iter_rows(min_row=2):
                    for cell in row:
                        cell.alignment = Alignment(wrap_text=True, vertical="top")
                    sheet.row_dimensions[row[0].row].height = 120 if sheet_name == "AI 검토" else 135
        try:
            os.replace(temp_path, output)
        except PermissionError as exc:
            raise PermissionError(
                "엑셀 파일이 열려 있어 AI 검토 시트를 저장하지 못했습니다. "
                "엑셀 파일을 닫고 다시 실행하세요."
            ) from exc
    finally:
        temp_path.unlink(missing_ok=True)


PUBLIC_FACTS = {
    "기준일", "재무제표 기준", "사업연도", "PER", "PER(배)", "PBR", "PBR(배)", "ROE(%)", "ROE",
    "매출 증가율(%)", "영업이익 증가율(%)", "영업이익 3년 변화(%)", "영업이익 직전해 변화(%)",
    "실적 경고", "시장", "업종", "현재가(원)", "현재종가(원)", "부채비율(%)", "순현금(억원)",
    "영업이익률(%)", "5년 평균 ROE(%)", "5년 평균 영업이익률(%)", "10년 평균 ROE(%)", "최근 ROE(연간, %)",
    "10년 평균 영업이익률(%)", "오너어닝(10년 평균, 억원)", "오너어닝(최근 1년, 억원)", "현금 감정사 v3(%)",
    "주의 신호", "장기 연수", "장기 체크(10년)", "현금 감정사(%)", "이익 감정사(%)",
}


def _normalize_code(value):
    if value is None:
        return None
    text = str(value).strip()
    if text.endswith(".0"):
        text = text[:-2]
    return text.zfill(6) if re.fullmatch(r"\d{1,6}", text) else None
