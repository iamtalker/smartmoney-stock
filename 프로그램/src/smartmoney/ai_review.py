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
    "Claude Code": {"Haiku 5.5": "claude-haiku-5-5", "Sonnet 5.5": "claude-sonnet-5-5", "Opus 5.5": "claude-opus-5-5"},
}
_CACHE: dict[tuple[str, str, str], list[dict]] = {}
TIMEOUT_SECONDS = 150
REVIEW_BATCH_SIZE = 3
MAX_OUTPUT_CHARS = 50000
MAX_PROMPT_CHARS = 40000
REVIEW_AREAS = (
    "매출·영업이익 흐름", "수익성·현금흐름", "재무 안정성", "가치 산정 점검", "자료 범위·한계",
)
EARNINGS_DROP_WARN_PCT = 30.0
MARGIN_DROP_OBSERVE_PP = 2.0
DEBT_OBSERVE_PCT = 100.0
DEBT_WARN_PCT = 200.0
OWNER_EARNINGS_WARN = 0.0


def compute_verdict(stock: dict) -> dict:
    """Compute the review verdict from rounded facts and annual financial rows."""
    facts = stock.get("facts", {}) if isinstance(stock.get("facts", {}), dict) else {}
    annual = stock.get("annual_financials", [])
    annual = [row for row in annual if isinstance(row, dict)] if isinstance(annual, list) else []
    by_year: dict[int, dict] = {}
    for row in annual:
        year_value = row.get("사업연도")
        if isinstance(year_value, Number) and not isinstance(year_value, bool):
            year = int(year_value)
        else:
            year = None
            for key in row:
                match = re.match(r"^(\d{4})\s+", str(key))
                if match:
                    year = int(match.group(1))
                    break
        if year:
            by_year[year] = row

    def annual_value(year: int | None, name: str):
        if year is None or year not in by_year:
            return None
        row = by_year[year]
        value = row.get(f"{year} {name}", row.get(name))
        return float(value) if isinstance(value, Number) and not isinstance(value, bool) else None

    def fact_value(*names):
        for name in names:
            value = facts.get(name)
            if isinstance(value, Number) and not isinstance(value, bool):
                return float(value)
        return None

    years = sorted(by_year)
    y = years[-1] if years else None
    op_y, op_y1, op_y2 = (annual_value(year, "영업이익(억원)") for year in
                           (y, y - 1 if y else None, y - 2 if y else None))
    net_y = annual_value(y, "순이익(억원)")
    cash_y = annual_value(y, "영업활동현금흐름(억원)")
    owner_y = annual_value(y, "오너어닝(억원)")
    debt = fact_value("부채비율(%)")
    net_cash = fact_value("순현금(억원)")
    rules: list[dict] = []

    def add(rule_id, text, evidence, area, kind):
        rules.append({"id": rule_id, "text": text, "evidence": evidence,
                      "area": area, "kind": kind})

    if op_y is not None and op_y1 is not None and op_y1 > 0:
        change = (op_y - op_y1) / op_y1 * 100
        if change <= -EARNINGS_DROP_WARN_PCT:
            add("R1", f"영업이익 {change:+.0f}% (R1)",
                f"{y}년 {op_y:,.1f}억원, {y-1}년 {op_y1:,.1f}억원", REVIEW_AREAS[0], "주의")
        elif change < 0:
            add("O1", f"영업이익 {change:+.0f}% (O1)",
                f"{y}년 {op_y:,.1f}억원, {y-1}년 {op_y1:,.1f}억원", REVIEW_AREAS[0], "관찰")
    if op_y2 is not None and op_y1 is not None and op_y is not None and op_y2 > op_y1 > op_y:
        add("R2", f"영업이익 {op_y2:,.1f}→{op_y1:,.1f}→{op_y:,.1f}억원 (R2)",
            f"{y-2}년 {op_y2:,.1f}억원 → {y-1}년 {op_y1:,.1f}억원 → {y}년 {op_y:,.1f}억원", REVIEW_AREAS[0], "주의")
    if op_y is not None and op_y <= 0:
        add("R3", f"영업이익 {op_y:,.1f}억원 (R3)", f"{y}년 영업이익 {op_y:,.1f}억원", REVIEW_AREAS[0], "주의")
    if net_y is not None and cash_y is not None and net_y > 0 and cash_y < net_y * 0.5:
        ratio = cash_y / net_y * 100
        add("R4", f"현금흐름/순이익 {ratio:.0f}% (R4)",
            f"현금흐름 {cash_y:,.1f}억원 / 순이익 {net_y:,.1f}억원", REVIEW_AREAS[1], "주의")
    owner_latest = owner_y if owner_y is not None else fact_value("오너어닝(최근 1년, 억원)")
    if owner_latest is not None and owner_latest < OWNER_EARNINGS_WARN:
        add("R5", f"오너어닝 {owner_latest:,.1f}억원 (R5)",
            f"최근 오너어닝 {owner_latest:,.1f}억원", REVIEW_AREAS[1], "주의")
    if debt is not None and net_cash is not None and debt > DEBT_WARN_PCT and net_cash < 0:
        add("R6", f"부채비율 {debt:.1f}%, 순현금 {net_cash:,.1f}억원 (R6)",
            f"부채비율 {debt:.1f}%, 순현금 {net_cash:,.1f}억원", REVIEW_AREAS[2], "주의")

    margins = [(year, annual_value(year, "영업이익률(%)")) for year in years]
    margins = [(year, value) for year, value in margins if value is not None]
    margin_y = annual_value(y, "영업이익률(%)")
    if margin_y is not None and margins:
        average = sum(value for _, value in margins) / len(margins)
        if average - margin_y > MARGIN_DROP_OBSERVE_PP:
            add("O2", f"영업이익률 평균보다 {average-margin_y:.1f}%p 낮음 (O2)",
                f"최근 {margin_y:.1f}%, 최근 자료 평균 {average:.1f}%", REVIEW_AREAS[1], "관찰")
    roe_latest = fact_value("최근 ROE(연간, %)")
    if roe_latest is None:
        roe_latest = annual_value(y, "ROE(%)")
    roe_average = fact_value("10년 평균 ROE(%)")
    if roe_latest is not None and roe_average is not None and roe_latest < roe_average:
        add("O3", f"최근 ROE {roe_latest:.1f}% < 10년 평균 {roe_average:.1f}% (O3)",
            f"최근 ROE {roe_latest:.1f}%, 10년 평균 {roe_average:.1f}%", REVIEW_AREAS[1], "관찰")
    if debt is not None and DEBT_OBSERVE_PCT <= debt <= DEBT_WARN_PCT:
        add("O4", f"부채비율 {debt:.1f}% (O4)", f"부채비율 {debt:.1f}%", REVIEW_AREAS[2], "관찰")

    missing_core = op_y is None and op_y1 is None
    insufficient = missing_core or len(years) < 3
    required_missing = {
        REVIEW_AREAS[0]: op_y is None or op_y1 is None or op_y2 is None,
        REVIEW_AREAS[1]: (net_y is None or cash_y is None or owner_latest is None
                          or margin_y is None or roe_latest is None or roe_average is None),
        REVIEW_AREAS[2]: debt is None or net_cash is None,
        REVIEW_AREAS[3]: op_y is None or op_y1 is None,
        REVIEW_AREAS[4]: len(years) < 5 or missing_core,
    }
    required_missing[REVIEW_AREAS[4]] = (len(years) < 5 or
                                          any(required_missing[area] for area in REVIEW_AREAS[:4]))
    warning = any(rule["kind"] == "주의" for rule in rules)
    overall = "자료 부족" if insufficient else ("주의" if warning else "통과")
    area_status = {}
    for area in REVIEW_AREAS:
        area_rules = [rule for rule in rules if rule["area"] == area]
        if area == REVIEW_AREAS[3] and any(rule["id"] in {"R1", "R3"} for rule in rules):
            area_status[area] = "관찰"
        elif area == REVIEW_AREAS[2] and debt is not None and net_cash is not None and debt < 100 and net_cash > 0:
            area_status[area] = "양호"
        elif any(rule["kind"] == "주의" for rule in area_rules):
            area_status[area] = "주의"
        elif any(rule["kind"] == "관찰" for rule in area_rules):
            area_status[area] = "관찰"
        elif required_missing[area]:
            area_status[area] = "자료 부족"
        else:
            area_status[area] = "양호"
    if insufficient:
        area_status[REVIEW_AREAS[4]] = "자료 부족"
    elif required_missing[REVIEW_AREAS[4]]:
        area_status[REVIEW_AREAS[4]] = "관찰"
    return {"status": overall, "areas": area_status, "rules": rules,
            "basis": " · ".join(rule["text"] for rule in rules) or "기준 이상 없음"}


class ReviewError(RuntimeError):
    pass


def ai_file_suffix(provider: str, model: str) -> str:
    """Return the shared filename suffix for an AI-reviewed workbook."""
    prefix = "claude-" if provider == "Claude Code" and not model.startswith("claude-") else ""
    return f"_AI-{prefix}{model}"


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


def _round_review_value(key: str, value):
    """Round review-only numeric inputs without changing source calculations."""
    if not isinstance(value, Number) or isinstance(value, bool):
        return value
    number = float(value)
    if not math.isfinite(number):
        return value
    field = re.sub(r"^\d{4}\s+", "", key)
    if "억원" in field:
        return round(number, 1) if abs(number) < 10 else round(number)
    if ("%" in field or "배" in field or field in {"PER", "PBR", "ROE"}
            or any(token in field for token in ("비율", "이익률", "증가율", "변화", "ROE", "PER", "PBR"))):
        return round(number, 1)
    return value


def _review_input_value(key: str, value, limit: int):
    rounded = _round_review_value(key, value)
    return rounded if isinstance(rounded, Number) and not isinstance(rounded, bool) else _clean_text(rounded, limit)


def _evidence_label_value(key: str, value) -> str:
    """Render an evidence field as a readable label and unit-bearing value."""
    unit = ""
    def clean_unit_parenthetical(match):
        nonlocal unit
        content = match.group(1)
        for token, rendered in (("억원", "억원"), ("%", "%"), ("배", "배")):
            if token in content:
                unit = rendered
                descriptor = content.replace(token, "").strip(" ,·")
                return f"({descriptor})" if descriptor else ""
        return match.group(0)
    key = re.sub(r"\(([^()]*)\)", clean_unit_parenthetical, key)
    if not unit and key in {"PER", "PBR"}:
        unit = "배"
    elif not unit and key == "ROE":
        unit = "%"
    if isinstance(value, Number) and not isinstance(value, bool):
        numeric = float(value)
        if math.isfinite(numeric):
            if unit == "%" or unit == "배" or (unit == "억원" and abs(numeric) < 10):
                shown = f"{numeric:,.1f}"
            else:
                shown = f"{numeric:,.0f}"
        else:
            shown = str(value)
    else:
        shown = str(value)
    return f"{key} {shown}{unit}"


def _estimated_row_height(values, widths, *, padding: float = 6) -> float:
    """Estimate wrapped Excel row height using Hangul as two display columns."""
    lines = 1
    for value, width in zip(values, widths):
        text = "" if value is None else str(value)
        capacity = max(1.0, float(width) - 2)
        used = 0.0
        wrapped = 1
        for char in text:
            used += 2 if ord(char) > 0x7F else 1
            if used > capacity:
                wrapped += 1
                used = 2 if ord(char) > 0x7F else 1
        lines = max(lines, wrapped)
    return lines * 15 + padding


def _prepare_stock(row: dict) -> dict:
    name, code = str(row.get("종목명", "")), _normalize_code(row.get("종목코드")) or ""
    if not re.fullmatch(r"\d{6}", code):
        raise ReviewError("종목코드를 검증하지 못했습니다")
    facts = {k: _review_input_value(k, v, 120) for k, v in row.items()
             if k in PUBLIC_FACTS and v is not None and not (isinstance(v, Number) and not math.isfinite(float(v)))}
    extra_facts = row.get("검토용 추가 사실", {})
    if isinstance(extra_facts, dict):
        facts.update({str(k): _review_input_value(str(k), v, 160) for k, v in extra_facts.items()
                      if v is not None and not (isinstance(v, Number) and not math.isfinite(float(v)))})
    annual_data = []
    annual = row.get("검토용 연도별 재무", [])
    if isinstance(annual, list):
        for year_row in annual[-6:]:
            if not isinstance(year_row, dict):
                continue
            clean = {str(k): _review_input_value(str(k), v, 80) for k, v in year_row.items()
                     if v is not None and not (isinstance(v, Number) and not math.isfinite(float(v)))}
            if clean:
                annual_data.append(clean)
    stock = {"name": _safe(name), "code": code, "facts": facts, "annual_financials": annual_data}
    stock["verdict"] = compute_verdict(stock)
    return stock


def review_rows(rows: list[dict], provider: str, model: str) -> list[dict]:
    """Review supplied financial history and validate every finding against supplied evidence."""
    if provider not in MODELS or model not in MODELS[provider].values():
        raise ReviewError("선택한 제공자·모델이 올바르지 않습니다")
    stocks = [_prepare_stock(row) for row in rows]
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
        "주어진 PER·가치 산정 입력과 최근 이익 흐름의 불일치 가능성을 점검하세요. 자료가 없으면 추정하지 말고 설명에서 자료 부족을 밝혀 주세요. "
        "각 종목에 코드가 계산한 종합 판정, 영역별 판정, 판정 규칙과 근거 숫자가 함께 제공됩니다. 판정은 주어진 값을 그대로 따르고 변경하지 마세요. "
        "설명은 제공된 사실을 요약하고 positive·risks·advice 및 각 영역의 reason에만 작성하세요. "
        "응답은 간결하게 작성하세요: summary는 1문장, positive·risks·advice는 각각 1문장, "
        "각 finding의 reason은 수치나 변화 방향을 포함한 한 문장(최대 45자)으로 제한하세요. "
        "근거는 입력에 있는 정확한 필드명(연도 접두사 포함) 중 핵심 1~2개만 나열하세요. "
        "advice는 다음 실적에서 확인할 지표 한 가지로 제한하고 매수·매도·보유 행동은 권하지 마세요. "
        "반드시 아래 구조의 JSON 배열만 반환하세요(코드 펜스 없이). 모든 종목에 5개 finding을 영역 순서대로 하나씩 포함하세요: "
        '{"code":"6 digits","summary":"핵심 판단 2~4문장",'
        '"positive":"수치로 뒷받침되는 긍정 요인", "risks":"확인할 위험 또는 확인되지 않은 점",'
        '"advice":"다음 공시에서 확인할 구체 지표",'
        '"findings":[{"area":"정해진 영역명",'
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
    if "annual_financials" not in stock or "facts" not in stock:
        stock = _prepare_stock(stock)
    verdict = stock.get("verdict") or compute_verdict(stock)
    code = stock.get("code", stock.get("종목코드"))
    if code is None:
        raise ReviewError("자료 부족 결과의 종목코드가 없습니다")
    return {
        "종목코드": code,
        "AI 검토": verdict["status"],
        "판정 근거": verdict["basis"],
        "검토 이유": "AI 설명 없음",
        "긍정 요인": "AI 설명 없음",
        "위험·확인 사항": "AI 설명 없음",
        "다음 점검 조언": "AI 설명 없음",
        "근거": "AI 설명 없음",
        "내부 실패 사유": note,
        "상세 검토": [{"검토 영역": area, "항목 판정": verdict["areas"][area],
                        "분석": "AI 설명 없음", "근거": ""}
                       for area in REVIEW_AREAS],
    }


def _validate_review_item(item: dict, stock: dict) -> dict:
    code = stock["code"]
    verdict = stock.get("verdict") or compute_verdict(stock)
    findings = item.get("findings")
    source_values = dict(stock["facts"])
    for year_row in stock["annual_financials"]:
        source_values.update(year_row)
    for metadata_field in ("기준일", "재무제표 기준", "보고서코드"):
        source_values.pop(metadata_field, None)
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
        area, evidence = finding.get("area"), finding.get("evidence")
        if (area not in areas or area in seen_areas
                or not isinstance(evidence, list)):
            raise ReviewError("AI 세부 검토를 검증하지 못했습니다")
        if any(not isinstance(ref, str) or ref not in source_fields for ref in evidence):
            raise ReviewError("AI 검토에 제공하지 않은 근거가 있습니다")
        reason = _safe(finding.get("reason", ""), 700)
        if not reason:
            raise ReviewError("AI 세부 검토 사유가 비었습니다")
        if verdict["areas"].get(area) != "자료 부족" and not evidence:
            raise ReviewError("AI 세부 검토에 뒷받침 근거가 없습니다")
        seen_areas.add(area)
        cited_fields.extend(ref for ref in evidence if ref not in cited_fields)
        evidence_text = " · ".join(_evidence_label_value(ref, source_values[ref]) for ref in evidence)
        checked_findings.append({"검토 영역": area, "항목 판정": verdict["areas"][area], "분석": reason,
                                 "근거": _safe(evidence_text, 1800)})
    if seen_areas != areas:
        raise ReviewError("AI 검토 영역이 누락됐습니다")
    summary = _safe(item.get("summary", item.get("reason", "")), 1200)
    if not summary:
        raise ReviewError("AI 응답 사유가 비었습니다")
    return {"종목코드": code, "AI 검토": verdict["status"], "판정 근거": verdict["basis"], "검토 이유": summary,
        "긍정 요인": _safe(item.get("positive", ""), 700) or "제공 자료에서 뚜렷한 긍정 요인을 특정하지 못했습니다.",
        "위험·확인 사항": _safe(item.get("risks", ""), 900) or "추가 확인 사항이 없다고 단정할 수 없습니다.",
        "다음 점검 조언": _safe(item.get("advice", ""), 700) or "다음 분기 매출·영업이익·현금흐름의 추이를 확인하세요.",
        "근거": _safe(" · ".join(_evidence_label_value(ref, source_values[ref]) for ref in cited_fields), 4000),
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
    asof_values = [str(value) for value in source.get("기준일", []) if value is not None and str(value).strip()]
    asof = next((value for value in asof_values if value != "자료 없음"), "자료 없음")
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
        review_frame = pd.DataFrame(completed).drop(columns=["상세 검토", "내부 실패 사유"], errors="ignore")
        review_columns = ["종목코드", "AI 검토", "판정 근거", "검토 이유", "긍정 요인",
                          "위험·확인 사항", "다음 점검 조언", "근거"]
        review_frame = review_frame.reindex(columns=review_columns)
        summary = source[leading].merge(review_frame, on="종목코드", how="left", validate="one_to_one")
        summary = summary.rename(columns={
            "추천순위": "순위", "종목코드": "코드",
            "AI 검토": "판정", "검토 이유": "요약", "긍정 요인": "좋은 점",
            "위험·확인 사항": "걱정되는 점", "다음 점검 조언": "다음에 볼 것",
        })
        details = []
        rank_by_code = dict(zip(source["종목코드"], source["추천순위"])) if "추천순위" in source else {}
        name_by_code = dict(zip(source["종목코드"], source["종목명"]))
        basis_by_code = dict(zip(source["종목코드"], source["재무제표 기준"])) if "재무제표 기준" in source else {}
        for item in completed:
            for finding_index, finding in enumerate(item.get("상세 검토", [])):
                basis = basis_by_code.get(item["종목코드"])
                if finding_index == 0 and basis is not None and pd.notna(basis) and str(basis).strip():
                    finding = dict(finding)
                    finding["분석"] = f"재무제표 기준: {basis} · {finding['분석']}"
                details.append({"추천순위": rank_by_code.get(item["종목코드"]),
                    "종목명": name_by_code.get(item["종목코드"]), "종목코드": item["종목코드"], **finding})
        detail_frame = pd.DataFrame(details, columns=["추천순위", "종목명", "종목코드", "검토 영역", "항목 판정", "분석", "근거"])
        detail_frame = detail_frame.rename(columns={"추천순위": "순위", "종목코드": "코드", "항목 판정": "판정"})
        _write_review_sheets(output, summary, detail_frame, provider, model, asof)

    batches = [rows[start:start + REVIEW_BATCH_SIZE] for start in range(0, len(rows), REVIEW_BATCH_SIZE)]
    if failure_reason:
        batches = []
        completed = [_insufficient_review(row, failure_reason) for row in rows]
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
            failure_notes.extend(f"{item['종목코드']}: {item['내부 실패 사유']}" for item in batch_review
                                 if item.get("내부 실패 사유"))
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


def _write_review_sheets(output: Path, summary, detail_frame, provider="", model="", asof="자료 없음") -> None:
    fd, temp_name = tempfile.mkstemp(prefix=f".{output.stem}-", suffix=".xlsx", dir=output.parent)
    os.close(fd)
    temp_path = Path(temp_name)
    wb = None
    try:
        shutil.copy2(output, temp_path)
        with pd.ExcelWriter(temp_path, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
            summary.to_excel(writer, sheet_name="AI 검토", index=False, startrow=1)
            detail_frame.to_excel(writer, sheet_name="AI 검토 상세", index=False, startrow=1)
        from openpyxl import load_workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        wb = load_workbook(temp_path)
        status_fills = {
            "통과": "E2F0D9", "양호": "E2F0D9", "관찰": "DDEBF7",
            "주의": "FFF2CC", "자료 부족": "E7E6E6",
        }
        thin_gray = Side(style="thin", color="D9E1F2")
        strong_gray = Side(style="medium", color="808080")

        def prepare_sheet(sheet, note, widths, header_row, status_column):
            sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(widths))
            note_cell = sheet.cell(1, 1, note)
            note_cell.font = Font(bold=True, color="404040")
            note_cell.alignment = Alignment(wrap_text=True, vertical="center")
            sheet.row_dimensions[1].height = 30
            sheet.freeze_panes = f"A{header_row + 1}"
            sheet.auto_filter.ref = f"A{header_row}:{sheet.cell(sheet.max_row, len(widths)).coordinate}"
            for col, width in enumerate(widths, 1):
                sheet.column_dimensions[sheet.cell(header_row, col).column_letter].width = width
            for row in range(header_row, sheet.max_row + 1):
                values = [sheet.cell(row, col).value for col in range(1, len(widths) + 1)]
                for cell in sheet[row][:len(widths)]:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
                if row == header_row:
                    for cell in sheet[row][:len(widths)]:
                        cell.font = Font(bold=True, color="FFFFFF")
                        cell.fill = PatternFill("solid", fgColor="44546A")
                    sheet.row_dimensions[row].height = 22
                else:
                    sheet.row_dimensions[row].height = _estimated_row_height(values, widths)
                    verdict = sheet.cell(row, status_column).value if status_column else None
                    if verdict in status_fills:
                        sheet.cell(row, status_column).fill = PatternFill("solid", fgColor=status_fills[verdict])
                for cell in sheet[row][:len(widths)]:
                    cell.border = Border(bottom=thin_gray)

        note = (f"AI 검토 — {provider} · {model} · 기준일 {asof} · "
                "재무제표 기준은 종목별 상세 참조 · 참고 의견이며 순위·가격에 반영하지 않음")
        width_by_header = {"순위": 8, "종목명": 20, "코드": 12, "판정": 12, "판정 근거": 48,
                           "요약": 44, "좋은 점": 34, "걱정되는 점": 38, "다음에 볼 것": 38, "근거": 55}
        summary_widths = [width_by_header.get(column, 24) for column in summary.columns]
        summary_sheet = wb["AI 검토"]
        prepare_sheet(summary_sheet, note, summary_widths, 2, list(summary.columns).index("판정") + 1)
        detail_widths = [8, 20, 12, 24, 12, 72, 60]
        detail_sheet = wb["AI 검토 상세"]
        prepare_sheet(detail_sheet, note, detail_widths, 2, 5)
        # Group each stock visually and avoid repeating identifiers on every finding.
        previous_code = object()
        group_start = 3
        for row in range(3, detail_sheet.max_row + 1):
            code = detail_sheet.cell(row, 3).value
            if code != previous_code:
                if row > 3:
                    for col in range(1, 8):
                        detail_sheet.cell(row, col).border = Border(top=strong_gray, bottom=thin_gray)
                group_start, previous_code = row, code
            else:
                for col in (1, 2, 3):
                    detail_sheet.cell(row, col).value = None
            verdict = detail_sheet.cell(row, 5).value
            if verdict in status_fills:
                detail_sheet.cell(row, 5).fill = PatternFill("solid", fgColor=status_fills[verdict])
        _write_main_review_columns(wb, summary)
        try:
            wb.save(temp_path)
        finally:
            wb.close()
        try:
            os.replace(temp_path, output)
        except PermissionError as exc:
            raise PermissionError(
                "엑셀 파일이 열려 있어 AI 검토 시트를 저장하지 못했습니다. "
                "엑셀 파일을 닫고 다시 실행하세요."
            ) from exc
    finally:
        if wb is not None:
            wb.close()
        temp_path.unlink(missing_ok=True)


def _write_main_review_columns(workbook, summary) -> None:
    """Refresh AI columns by code while preserving the main recommendation rows."""
    from openpyxl.styles import Alignment, Font, PatternFill
    if "v9 가치 추천" in workbook.sheetnames:
        sheet = workbook["v9 가치 추천"]
        headers = {str(sheet.cell(1, col).value): col for col in range(1, sheet.max_column + 1)}
        code_col = headers.get("종목코드")
        if code_col:
            verdict_col = headers.get("AI 판정")
            line_col = headers.get("AI 한줄")
            next_col = sheet.max_column + 1
            if verdict_col is None:
                verdict_col = next_col
                sheet.cell(1, verdict_col, "AI 판정")
                next_col += 1
            if line_col is None:
                line_col = next_col
                sheet.cell(1, line_col, "AI 한줄")
            by_code = {str(row.get("코드", "")).zfill(6): row for row in summary.to_dict(orient="records")}
            for row in range(2, sheet.max_row + 1):
                code = _normalize_code(sheet.cell(row, code_col).value)
                review = by_code.get(code)
                sheet.cell(row, verdict_col).value = None
                sheet.cell(row, line_col).value = None
                if review:
                    verdict = review.get("판정")
                    sheet.cell(row, verdict_col, verdict)
                    sheet.cell(row, line_col, review.get("요약"))
                    color = {"통과": "E2F0D9", "양호": "E2F0D9", "관찰": "DDEBF7",
                             "주의": "FFF2CC", "자료 부족": "E7E6E6"}.get(verdict)
                    if color:
                        sheet.cell(row, verdict_col).fill = PatternFill("solid", fgColor=color)
            sheet.column_dimensions[sheet.cell(1, verdict_col).column_letter].width = 14
            sheet.column_dimensions[sheet.cell(1, line_col).column_letter].width = 50
            for col in (verdict_col, line_col):
                header = sheet.cell(1, col)
                header.font = Font(bold=True)
                header.fill = PatternFill("solid", fgColor="E7E6E6")
                header.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            sheet.row_dimensions[1].height = 32
            for row in range(2, sheet.max_row + 1):
                sheet.cell(row, verdict_col).alignment = Alignment(horizontal="center", vertical="center", wrap_text=False)
                sheet.cell(row, line_col).alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
                sheet.row_dimensions[row].height = 18

    # The single-stock workbook has a compact conclusion row instead of recommendation rows.
    if "진단 요약" in workbook.sheetnames and len(summary) == 1:
        sheet = workbook["진단 요약"]
        headers = {str(sheet.cell(1, col).value): col for col in range(1, sheet.max_column + 1)}
        verdict_col = headers.get("AI 판정", sheet.max_column + 1)
        line_col = headers.get("AI 한줄", max(sheet.max_column + 1, verdict_col + 1))
        sheet.cell(1, verdict_col, "AI 판정")
        sheet.cell(1, line_col, "AI 한줄")
        item = summary.iloc[0]
        for row in range(2, sheet.max_row + 1):
            if sheet.cell(row, 1).value == "결론":
                sheet.cell(row, verdict_col, item.get("판정"))
                sheet.cell(row, line_col, item.get("요약"))
                verdict_col = line_col - 1
                color = {"통과": "E2F0D9", "양호": "E2F0D9", "관찰": "DDEBF7",
                         "주의": "FFF2CC", "자료 부족": "E7E6E6"}.get(item.get("판정"))
                if color:
                    sheet.cell(row, verdict_col).fill = PatternFill("solid", fgColor=color)
                sheet.cell(row, verdict_col).alignment = Alignment(horizontal="center", vertical="center", wrap_text=False)
                sheet.cell(row, line_col).alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
                sheet.row_dimensions[row].height = 18
                break
        sheet.column_dimensions[sheet.cell(1, verdict_col).column_letter].width = 14
        sheet.column_dimensions[sheet.cell(1, line_col).column_letter].width = 50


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
