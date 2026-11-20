"""Optional, subscription-authenticated CLI review for the friendly v9 workbook."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PROVIDERS = ("Codex", "Claude Code")
MODELS = {
    "Codex": {"GPT-6 Luna": "gpt-6-luna", "GPT-5.6 Luna": "gpt-5.6-luna", "GPT-6.1 Terra": "gpt-6.1-terra", "GPT-6.2 Sol": "gpt-6.2-sol"},
    "Claude Code": {"Haiku": "haiku", "Sonnet": "sonnet", "Opus": "opus"},
}
_CACHE: dict[tuple[str, str, str], list[dict]] = {}
TIMEOUT_SECONDS = 90
MAX_OUTPUT_CHARS = 30000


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
            raise ReviewError("CLI 시간이 초과됐습니다") from exc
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


def _safe(value) -> str:
    text = "" if value is None else str(value)
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text).strip()
    if text.startswith(("=", "+", "-", "@", "\t", "\r")):
        text = "'" + text
    return text[:350]


def review_rows(rows: list[dict], provider: str, model: str) -> list[dict]:
    """Validate mocked or real CLI output against the exact stock coverage and evidence contract."""
    if provider not in MODELS or model not in MODELS[provider].values():
        raise ReviewError("선택한 제공자·모델이 올바르지 않습니다")
    stocks = []
    for row in rows:
        name, code = str(row.get("종목명", "")), _normalize_code(row.get("종목코드")) or ""
        if not re.fullmatch(r"\d{6}", code):
            raise ReviewError("종목코드를 검증하지 못했습니다")
        facts = {k: _safe(v) for k, v in row.items() if k in PUBLIC_FACTS and v is not None}
        stocks.append({"name": _safe(name), "code": code, "facts": facts})
    if not stocks:
        return []
    if len(stocks) > 10:
        raise ReviewError("v9 검토 종목 수가 허용 범위를 넘었습니다")
    allowed = {stock["code"] for stock in stocks}
    prompt = ("Review these supplied public market and financial facts only. Dates and financial basis are included when known. Return ONLY JSON array, one object per code: "
        '{"code":"6 digits","status":"통과|주의|자료 부족","reason":"short Korean reason",'
        '"evidence":["exact supplied field name"]}. Never make a buy/sell recommendation. Use 자료 부족 '
        "when evidence is inadequate; no unsupported claims. Data: " + json.dumps(stocks, ensure_ascii=False))
    if len(prompt) > 18000:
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
        if not isinstance(parsed, list) or len(parsed) != len(allowed):
            raise ReviewError("AI 응답 종목 수가 맞지 않습니다")
        seen, validated = set(), []
        for item in parsed:
            if not isinstance(item, dict):
                raise ReviewError("AI 응답 항목 형식이 잘못됐습니다")
            code = _normalize_code(item.get("code")) or ""
            status, evidence = item.get("status"), item.get("evidence")
            if code not in allowed or code in seen or status not in {"통과", "주의", "자료 부족"} or not isinstance(evidence, list):
                raise ReviewError("AI 응답을 검증하지 못했습니다")
            source_fields = {k for stock in stocks if stock["code"] == code for k in stock["facts"]}
            if any(ref not in source_fields for ref in evidence):
                raise ReviewError("AI 응답에 제공하지 않은 근거가 있습니다")
            reason = _safe(item.get("reason", ""))
            if not reason:
                raise ReviewError("AI 응답 사유가 비었습니다")
            seen.add(code)
            validated.append({"종목코드": code, "AI 검토": status, "검토 이유": reason,
                "근거": _safe(", ".join(evidence))})
        if seen != allowed:
            raise ReviewError("AI 응답 종목이 누락됐습니다")
        _CACHE[key] = validated
    return [dict(row) for row in _CACHE[key]]


def append_review_sheet(output: Path, source, provider: str, model: str) -> None:
    """Append the isolated review sheet, preserving every existing workbook sheet and value."""
    import pandas as pd

    if not {"종목명", "종목코드"}.issubset(source.columns):
        raise ReviewError("v9 추천 자료가 없습니다")
    source = source.copy()
    source["종목코드"] = source["종목코드"].map(_normalize_code)
    if source["종목코드"].isna().any() or source["종목코드"].duplicated().any():
        raise ReviewError("종목코드가 비었거나 중복됐습니다")
    if "추천순위" not in source and "순위" in source:
        source["추천순위"] = source["순위"]
    source = source.sort_values("추천순위", kind="stable") if "추천순위" in source else source
    source = source[[c for c in source.columns if c in PUBLIC_FACTS or c in {"종목명", "종목코드", "추천순위"}]].copy()
    reviewed = review_rows(source.to_dict(orient="records"), provider, model)
    review_frame = pd.DataFrame(reviewed, columns=["종목코드", "AI 검토", "검토 이유", "근거"])
    if "추천순위" in source:
        leading = ["추천순위", "종목명", "종목코드"]
    else:
        leading = ["종목명", "종목코드"]
    review_frame = source[leading].merge(review_frame, on="종목코드", how="left", validate="one_to_one")
    fd, temp_name = tempfile.mkstemp(prefix=f".{output.stem}-", suffix=".xlsx", dir=output.parent)
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        shutil.copy2(output, temp_path)
        with pd.ExcelWriter(temp_path, engine="openpyxl", mode="a", if_sheet_exists="replace") as writer:
            review_frame.to_excel(writer, sheet_name="AI 검토", index=False)
            sheet = writer.sheets["AI 검토"]
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for column, width in {"A": 11, "B": 22, "C": 12, "D": 55, "E": 35}.items():
                sheet.column_dimensions[column].width = width
        os.replace(temp_path, output)
    finally:
        temp_path.unlink(missing_ok=True)


PUBLIC_FACTS = {"기준일", "재무제표 기준", "PER", "PER(배)", "ROE(%)", "ROE", "매출 증가율(%)", "영업이익 증가율(%)",
                "실적 경고", "시장", "업종", "현재가(원)", "현재종가(원)", "PBR", "PBR(배)", "부채비율(%)",
                "영업이익률(%)", "5년 평균 ROE(%)", "5년 평균 영업이익률(%)", "주의 신호"}


def _normalize_code(value):
    if value is None:
        return None
    text = str(value).strip()
    if text.endswith(".0"):
        text = text[:-2]
    return text.zfill(6) if re.fullmatch(r"\d{1,6}", text) else None
