"""종목 진단기: one stock through the same rule-v3 judgment the 추천기 uses, laid out to be read.

For a stock (name or code) and a 기준일 (default the latest trading day) it shows each 고정 check
with its number, the two appraisers and the 목표주가, the catalysts, ten years of statements, and
charts — price with 10·20·60·120-day averages, volume, 일목균형표 (from the 한국투자 high/low) and
cumulative investor flows. Only data known on the 기준일 is used, as in the 추천기.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
import re

import pandas as pd
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill

from smartmoney import gui_excel as g
from smartmoney.analysis import kis
from smartmoney.analysis.opendart import (
    CORP_CODE_PATH, FS_NAMES, REPORT_CODES, _annual_series, _fetch_statement_rows, _NoStatement, fetch_per_batch,
    load_api_key, load_corp_codes,
)
from smartmoney.analysis.price import _subtract_months, analyze_prices
from smartmoney.analysis.valuation import (
    CHECK_MARGIN, CHECK_MAX_DEBT, CHECK_ROE, LONG_MIN_YEARS, LONG_YEARS, is_financial as _is_financial_code, owner_earnings,
)

CHART_DAYS = 250  # about a year of trading days on the charts


def _all_prices_rule_ok(buy, first, second, industry, years_on_file) -> bool:
    return (not _is_financial_code(str(industry or ""))
            and not (years_on_file is not None and years_on_file < LONG_MIN_YEARS)
            and all(value is not None and value > 0 for value in (buy, first, second)))
PASS, FAIL, NA = "✅ 통과", "❌ 탈락", "— 판단 불가"


LETTERS = {**dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    "에이 비 씨 디 이 에프 지 에이치 아이 제이 케이 엘 엠 엔 오 피 큐 알 에스 티 유 브이 더블유 엑스 와이 제트").split())), "&": "앤"}


def _spoken(text: str) -> str:
    """영문 약자를 한글 발음으로: 'SDS'·'에스디에스', 'LG'·'엘지'가 같은 이름이 되게(2026-09-28 '삼성SDS')."""
    return "".join(LETTERS.get(ch, ch) for ch in text.replace(" ", "").upper())


def resolve(query: str) -> tuple[str, str]:
    """(code, name) from a 6-character code or a name (exact, else the one name containing it)."""
    stocks, _ = g.kis_stocks_and_day()
    text = query.strip()
    # 대소문자·띄어쓰기 무시(2026-09-27: 'sk하이닉스'·'SK 하이닉스'가 안 찾아짐)
    key = text.replace(" ", "").upper()
    for code, name in stocks:
        if key == code or key == name.replace(" ", "").upper():
            return code, name
    found = [(code, name) for code, name in stocks if key in name.replace(" ", "").upper()]
    if not found:  # 영문·한글 표기가 다를 때(삼성SDS → 삼성에스디에스, 엘지전자 → LG전자)
        spoken = _spoken(text)
        exact = [(code, name) for code, name in stocks if _spoken(name) == spoken]
        found = exact or [(code, name) for code, name in stocks if spoken in _spoken(name)]
    if len(found) == 1:
        return found[0]
    if not found:
        raise ValueError(f"'{text}' 종목을 찾지 못했습니다 (코스피·코스닥, 가격 자료에 있는 종목만).")
    raise ValueError(f"'{text}'이(가) 들어간 종목이 여러 개입니다: " + ", ".join(name for _, name in found[:10]))


def _supply_top(code: str, end: date) -> bool | None:
    """Whether the stock was in that day's frozen top-30 supply pool, from the 추천기 result of
    that 기준일 if one exists (the rank needs every stock); None when there is none."""
    runs = sorted(
        path for path in g.result_files() if g.result_day(path) == f"{end:%Y%m%d}" and "사용자조건" not in path.name
    )
    if not runs:
        return None
    supply = pd.read_excel(runs[-1], "수급 전체 분석", dtype={"종목코드": str})
    supply["종목코드"] = supply["종목코드"].str.zfill(6)
    pool = g.eligible_scores(supply).sort_values("수급가격점수", ascending=False).head(g.FROZEN_RULES.pool)
    return code in set(pool["종목코드"])


_TEN_MEMO: dict[tuple, pd.DataFrame] = {}


def _ten_years(api_key: str, code: str, annual_year: int, fs_label: str) -> pd.DataFrame:
    """Yearly lines from the same four annual reports the v3 view reads (cached, no new calls).
    2026-10-04: 비어 있지 않은 결과는 프로세스 안에서 다시 씀(전략 시험·백테스트가 같은 종목을 수없이 부름). 복사본을 돌려줌."""
    key = (code, annual_year, fs_label)
    if key in _TEN_MEMO:
        return _TEN_MEMO[key].copy()
    table = _ten_years_uncached(api_key, code, annual_year, fs_label)
    if len(table):
        _TEN_MEMO[key] = table
        return table.copy()
    return table


def _ten_years_uncached(api_key: str, code: str, annual_year: int, fs_label: str) -> pd.DataFrame:
    corps = load_corp_codes(api_key, CORP_CODE_PATH)
    corp = corps.get(code)
    fs_div = next((key for key, label in FS_NAMES.items() if label == fs_label), "CFS")
    years: dict[int, dict] = {}
    if corp:
        for back in (0, 2, 5, 8):
            try:
                rows = _fetch_statement_rows(api_key, corp["corp_code"], annual_year - back, "11011", fs_div)
            except _NoStatement:
                continue
            for year, values in _annual_series(rows, annual_year - back).items():
                years.setdefault(year, values)
    recent = sorted(years, reverse=True)[:LONG_YEARS]
    ratios = [years[y]["ppe"] / years[y]["revenue"] for y in recent if years[y].get("ppe") and years[y].get("revenue")]
    ppe_to_sales = sum(ratios) / len(ratios) if ratios else None
    table = []
    for year in sorted(recent):
        data = years[year]
        revenue, op, net, equity = (data.get(k) for k in ("revenue", "operating_income", "net_income", "equity"))
        oe = owner_earnings(years, year, ppe_to_sales)
        table.append({
            "사업연도": year,
            "매출(억원)": revenue / 1e8 if revenue is not None else None,
            "영업이익(억원)": op / 1e8 if op is not None else None,
            "순이익(억원)": net / 1e8 if net is not None else None,
            "영업이익률(%)": op / revenue * 100 if op is not None and revenue else None,
            "ROE(%)": net / equity * 100 if net is not None and equity else None,
            "영업활동현금흐름(억원)": data["cfo"] / 1e8 if data.get("cfo") is not None else None,
            "오너어닝(억원)": oe / 1e8 if oe is not None else None,
        })
    return pd.DataFrame(table)


def _chart_table(daily: pd.DataFrame, end: date) -> pd.DataFrame:
    """Price, averages, 일목균형표 lines and cumulative flows by day (선행스팬 drawn 26 days ahead)."""
    days = daily.loc[daily["date"] <= end.strftime("%Y%m%d")].copy()
    for column in ("stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr", "acml_vol"):
        days[column] = pd.to_numeric(days[column], errors="coerce") if column in days else float("nan")
    close, high, low = days["stck_clpr"], days["stck_hgpr"], days["stck_lwpr"]
    out = pd.DataFrame({
        "날짜": pd.to_datetime(days["date"], format="%Y%m%d"),
        "시가": days["stck_oprc"], "고가": high, "저가": low, "종가": close, "거래량": days["acml_vol"],
    })
    for n in (10, 20, 60, 120):
        out[f"{n}일선"] = close.rolling(n).mean()
    turning = (high.rolling(9).max() + low.rolling(9).min()) / 2
    base = (high.rolling(26).max() + low.rolling(26).min()) / 2
    span1 = (turning + base) / 2
    span2 = (high.rolling(52).max() + low.rolling(52).min()) / 2
    out["전환선"], out["기준선"] = turning, base
    out["후행스팬"] = close.shift(-26)
    for who, label in (("frgn", "외국인"), ("orgn", "기관"), ("prsn", "개인")):
        column = f"{who}_ntby_tr_pbmn"
        values = pd.to_numeric(days[column], errors="coerce") if column in days else pd.Series(0.0, index=days.index)
        out[f"{label} 누적 순매수(억원)"] = (values.fillna(0) * kis.AMOUNT_UNIT / 1e8).cumsum()
    out = out.reset_index(drop=True)
    # 선행스팬 are drawn 26 trading days ahead: extend the table into the future for them.
    future = pd.bdate_range(out["날짜"].iloc[-1] + timedelta(days=1), periods=26) if len(out) else []
    out = pd.concat([out, pd.DataFrame({"날짜": future})], ignore_index=True)
    out["선행스팬1"] = pd.concat([pd.Series([None] * 26), span1.reset_index(drop=True)], ignore_index=True).iloc[: len(out)].values
    out["선행스팬2"] = pd.concat([pd.Series([None] * 26), span2.reset_index(drop=True)], ignore_index=True).iloc[: len(out)].values
    return out.tail(CHART_DAYS + 26).reset_index(drop=True)


GROWTH_YEARS = 10  # 성장 감정사: high growth for this many years, then TERMINAL_GROWTH for good
TERMINAL_GROWTH = 0.03


GROWTH_CAP = 0.30  # the past rate used by 성장 감정사 is held to 0~30% so one boom decade cannot run away


def growth_value(start_earnings: float, growth: float, rate: float = 0.10) -> float:
    """Value of owner earnings growing `growth` a year for GROWTH_YEARS, then TERMINAL_GROWTH."""
    total, earnings = 0.0, start_earnings
    for year in range(1, GROWTH_YEARS + 1):
        earnings *= 1 + growth
        total += earnings / (1 + rate) ** year
    return total + earnings * (1 + TERMINAL_GROWTH) / (rate - TERMINAL_GROWTH) / (1 + rate) ** GROWTH_YEARS


def implied_growth(price_value: float, start_earnings: float, rate: float = 0.10) -> float | None:
    """The yearly growth over GROWTH_YEARS that makes owner earnings starting at `start_earnings`
    worth `price_value` at `rate`, fading to TERMINAL_GROWTH afterwards (reverse DCF)."""
    if not price_value or not start_earnings or start_earnings <= 0 or price_value <= 0:
        return None

    def value(growth: float) -> float:
        total, earnings = 0.0, start_earnings
        for year in range(1, GROWTH_YEARS + 1):
            earnings *= 1 + growth
            total += earnings / (1 + rate) ** year
        return total + earnings * (1 + TERMINAL_GROWTH) / (rate - TERMINAL_GROWTH) / (1 + rate) ** GROWTH_YEARS

    low, high = -0.5, 3.0
    if value(high) < price_value:
        return None
    for _ in range(100):
        middle = (low + high) / 2
        low, high = (middle, high) if value(middle) < price_value else (low, middle)
    return middle


def diagnose(query: str, as_of: date | None = None, progress=None,
             ai_options: tuple[str, str] | None = None) -> tuple[Path, list[str]]:
    """Write the 종목진단 workbook and return it with a few summary lines."""
    say = progress or (lambda message: None)
    code, name = resolve(query)
    stocks, latest = g.kis_stocks_and_day()
    end = as_of or datetime.strptime(latest, "%Y%m%d").date()
    made = g.DIAGNOSE_DIR / f"{name}_{end:%Y-%m-%d}기준.xlsx"
    reviewed = sorted(g.DIAGNOSE_DIR.glob(f"{made.stem}_AI-*.xlsx"), key=lambda path: path.stat().st_mtime)
    reusable = reviewed[-1] if reviewed and not ai_options else made
    # 같은 종목·같은 날 파일이 있으면 그대로 열되, 그 뒤에 프로그램(분석 코드)이 바뀌었으면 새로 만듦(2026-09-27)
    from smartmoney import v4 as v4rule
    code_time = max(Path(__file__).stat().st_mtime, (Path(__file__).parent / "v4.py").stat().st_mtime,
                    *([v4rule.TAG_PATH.stat().st_mtime] if v4rule.TAG_PATH.exists() else []))  # 태그 파일을 고쳐도 새로 만듦
    if reusable.exists() and reusable.stat().st_mtime >= code_time:  # analysed already with this code: open that, fetch nothing
        try:
            verdict = str(pd.read_excel(reusable, "진단 요약").iloc[0]["값"])
        except Exception:
            verdict = ""
        return reusable, [f"{name}({code}) {end:%Y-%m-%d} — 이미 만든 결과를 엽니다", verdict]
    start = _subtract_months(end, 3)
    key, secret = kis.load_keys()
    if not key:
        raise RuntimeError("한국투자 키가 없습니다 — 설정에서 넣어 주세요.")
    say(f"{name}: 한국투자 수급·시세 확인 중...")
    kis.collect([(code, name)], key, secret, end - timedelta(days=int(CHART_DAYS * 1.6)), end)
    daily = kis._read(kis.DAILY_DIR / f"{code}.csv")
    window = daily.loc[(daily["date"] >= start.strftime("%Y%m%d")) & (daily["date"] <= end.strftime("%Y%m%d"))]
    flows = {label: pd.to_numeric(window.get(f"{who}_ntby_tr_pbmn"), errors="coerce").sum() * kis.AMOUNT_UNIT
             for who, label in (("frgn", "외국인"), ("orgn", "기관"), ("prsn", "개인"))}
    merged = pd.DataFrame([{
        "종목명": name, "외국인": flows["외국인"], "기관": flows["기관"], "개인(순매수원금)": flows["개인"],
        "개인(부호반전)": -flows["개인"], "총합계(스마트머니우위)": flows["외국인"] + flows["기관"] - flows["개인"],
    }])
    say(f"{name}: 가격 분석 중...")
    scores, price_errors, _ = analyze_prices(merged, 3, as_of=as_of)
    if scores.empty:
        raise RuntimeError(f"{name} 가격을 분석하지 못했습니다: " + "; ".join(price_errors["오류"].astype(str)))
    say(f"{name}: OpenDART 재무 확인 중...")
    api_key = load_api_key(g.DART_KEY_PATH)
    year, report_name = g.latest_report_default(datetime.combine(end, datetime.min.time()))
    rows, dart_errors, _ = fetch_per_batch(
        [{"종목명": name, "종목코드": code}], api_key, year, REPORT_CODES[report_name],
        CORP_CODE_PATH,
        prices=g.past_prices(scores, as_of) if as_of is not None else None,
    )
    value = pd.DataFrame(rows).reindex(columns=["종목코드", *g.VALUE_COLUMNS, *g.LOOKUP_COLUMNS])
    frame = scores.drop(columns=[c for c in g.VALUE_COLUMNS if c in scores]).merge(value, on="종목코드")
    frame = frame.join(g.v3_appraisers(frame))
    row = frame.iloc[0]

    def number(column: str) -> float | None:
        value = pd.to_numeric(pd.Series([row.get(column)]), errors="coerce").iloc[0]
        return None if pd.isna(value) else float(value)

    raw_long_text = row.get("장기 체크(10년)")
    long_text = "" if pd.isna(raw_long_text) else str(raw_long_text)
    passed = set(re.search(r"\(([^)]*)\)", long_text).group(1).split("·")) if "(" in long_text else set()
    years_on_file = number("장기 연수")
    label = str(row.get("가치 판단") or "")
    trading = number("20일 평균 거래대금(원)")
    cash, earn = number("현금 감정사(%)"), number("이익 감정사(%)")
    margin = min(cash, earn) if cash is not None and earn is not None else None
    close = number("현재종가(원)")
    target = close * (1 + margin / 100) if close and margin is not None else None
    financial = _is_financial_code(str(row.get("업종코드") or ""))

    def mark(ok: bool | None) -> str:
        return NA if ok is None else PASS if ok else FAIL

    enough = None if financial else (years_on_file or 0) >= LONG_MIN_YEARS
    optional = sum(name in passed for name in ("ROE", "저부채", "마진"))
    checks = [
        ("고정", "연간 재무 자료", f"최소 {LONG_MIN_YEARS}년", f"{years_on_file:.0f}년" if years_on_file else "-", mark(enough)),
        ("고정", "10년 영업적자 0년", "모든 해 영업이익 > 0",
         "모든 해 영업흑자" if "영업흑자" in passed else "영업적자(또는 영업이익 없는) 해 있음" if not financial and enough else "-",
         mark(None if financial or not enough else "영업흑자" in passed)),
        ("고정", "오너어닝 플러스", "80% 연도 이상",
         (f"10년 평균 {number('오너어닝(10년 평균, 억원)'):,.0f}억" if number('오너어닝(10년 평균, 억원)') is not None else "10년 평균 자료 없음")
          + (f", 최근 {number('오너어닝(최근 1년, 억원)'):,.0f}억" if number('오너어닝(최근 1년, 억원)') is not None else ", 최근 자료 없음"),
         mark(None if financial or not enough else "현금" in passed)),
        ("고정", "선택 2개 이상", f"ROE {CHECK_ROE:g}%(80% 연도)·부채 {CHECK_MAX_DEBT:g}% 미만·10년 평균 이익률 {CHECK_MARGIN:g}%",
         f"{'☑' if 'ROE' in passed else '☐'} ① ROE는 {CHECK_ROE:g}% 이상인 해가 전체의 80% 이상이어야 합니다. {{ROE판정}}{'만족합니다' if 'ROE' in passed else '부족합니다'}. / "
         + (f"{'☑' if '저부채' in passed else '☐'} ② 부채비율은 {CHECK_MAX_DEBT:g}% 미만이어야 합니다. 지금 {number('부채비율(%)'):.0f}%라서 {'만족합니다' if '저부채' in passed else '부족합니다'}. / "
            if number('부채비율(%)') is not None else f"{'☑' if '저부채' in passed else '☐'} ② 현재 부채비율 자료 없음. / ")
         + (f"{'☑' if '마진' in passed else '☐'} ③ 10년 평균 영업이익률은 {CHECK_MARGIN:g}% 이상이어야 합니다. {number('10년 평균 영업이익률(%)'):.1f}%라서 {'만족합니다' if '마진' in passed else '부족합니다'}."
            if number('10년 평균 영업이익률(%)') is not None else f"{'☑' if '마진' in passed else '☐'} ③ 10년 평균 영업이익률 자료 없음."),
         mark(None if financial or not enough else optional >= 2)),
        ("고정", "재무 주의 신호 없음", "판단불가·주의가 아님", f"{label} {row.get('주의 신호') or ''}".strip(), mark(label not in ("판단불가", "주의(일회성 의심)", "주의(데이터 확인)"))),
        ("고정", "거래대금", f"20일 평균 {g.MIN_TRADING_VALUE / 1e8:g}억 원 이상",
         "자료 없음" if trading is None else (f"{trading / 1e8:.1f}억 원" if trading >= 1e8 else "1억 원 미만"),
         mark(None if trading is None else trading >= g.MIN_TRADING_VALUE)),
        ("저평가", "현금 감정사", "> 0%", f"{cash:+.1f}%" if cash is not None else "-", mark(None if cash is None else cash > 0)),
        ("저평가", "이익 감정사", "> 0%", f"{earn:+.1f}%" if earn is not None else "-", mark(None if earn is None else earn > 0)),
    ]
    # v7·v9(2026-10-03): 해외 법인·중국 기업은 가치주에서 제외. 사업 성격 태그(v6로 시험했으나 불채택)는 참고 문구로만 보여 줌
    tags = v4rule.load_tags()
    tag_reason = v4rule.exclusion_reason(code, tags)
    tag_row = tags.get(str(code).zfill(6), {})
    tag_note = (f"사업 성격 태그 {tag_row['태그']} — {tag_row.get('근거', '')} (참고, 규칙엔 안 씀)"
                if tag_row.get("태그") not in (None, "", "없음") else "")
    if tag_reason:
        checks.append(("사업 성격", "사업 성격", "해외 법인·중국 기업이 아님", tag_reason, FAIL))
    # v9: 영업이익이 계속 줄어드는 회사(3년 전보다 낮고 직전 해보다도 낮음)는 가치주에서 제외, 회복 중이면 통과(사용자 결정 2026-10-03)
    trend_year = year - 1 if REPORT_CODES[report_name] != "11011" else year
    op_now, op_then, op_change, op_prev = v4rule.operating_trend(api_key, code, trend_year, str(row.get("재무제표 기준") or ""))
    if op_change is None:
        trend_value, trend_result = "판단 안 함(3년 전 영업이익이 0 이하이거나 자료가 없음)", PASS
    else:
        trend_value = (f"{trend_year - v4rule.TREND_YEARS}년 {op_then:,.0f}억 → {trend_year - 1}년 {op_prev:,.0f}억 → {trend_year}년 {op_now:,.0f}억 "
                       f"(3년 전 대비 {op_change:+.0f}%)" if op_prev is not None else f"{trend_year}년 {op_now:,.0f}억 vs {trend_year - v4rule.TREND_YEARS}년 {op_then:,.0f}억 ({op_change:+.0f}%)")
        trend_result = FAIL if v4rule.keeps_shrinking(op_now, op_change, op_prev) else PASS
    checks.append(("추세", "3년 이익 추세", "계속 줄어들지 않음(3년 전보다 낮고 직전 해보다도 낮으면 탈락, 회복 중이면 통과)", trend_value, trend_result))
    fixed_ok = all(result == PASS for *_, result in checks)
    fixed_only_ok = all(result == PASS for kind, *_, result in checks if kind not in ("사업 성격", "추세"))
    if not tag_reason and trend_result == FAIL:
        tag_reason = f"영업이익이 계속 줄어드는 중 — {trend_value}"
    tag_penalty = []
    supply_ok = flows["외국인"] > 0 and flows["기관"] > 0 and flows["개인"] < 0
    top = _supply_top(code, end)
    aligned = bool(row.get("완전 정배열(10·20·60·120)")) if pd.notna(row.get("완전 정배열(10·20·60·120)")) else False
    catalysts = [
        ("수급 상위 30", g.CATALYST_WEIGHTS.get("수급 상위", 1) if top else 0,
         "확인 불가 — 그날 추천기 결과가 없음" if top is None else ("상위 30 안" if top else "상위 30 밖")),
        ("수급", g.CATALYST_WEIGHTS.get("수급", 1) if supply_ok else 0,
         f"3개월 외국인 {flows['외국인'] / 1e8:+,.0f}억, 기관 {flows['기관'] / 1e8:+,.0f}억, 개인 {flows['개인'] / 1e8:+,.0f}억"),
        ("완전 정배열", 1 if aligned else 0, "10≥20≥60≥120일선" + (" 맞음" if aligned else " 아님")),
    ]
    score = sum(points for _, points, _ in catalysts)
    say(f"{name}: 엑셀 만드는 중...")
    annual_year = year - 1 if REPORT_CODES[report_name] != "11011" else year
    statements = _ten_years(api_key, code, annual_year, str(row.get("재무제표 기준") or ""))
    roe_series = pd.to_numeric(statements.get("ROE(%)"), errors="coerce").dropna() if len(statements) else pd.Series(dtype=float)
    roe_text = (f"{len(roe_series)}년 중 {int((roe_series >= CHECK_ROE).sum())}년({(roe_series >= CHECK_ROE).mean():.0%})만 넘어서 "
                if len(roe_series) else "")
    roe_text = roe_text.replace("만 넘어서", "이 넘어서") if len(roe_series) and (roe_series >= CHECK_ROE).mean() >= 0.8 else roe_text
    if not roe_text:
        roe_avg_for_text = number("10년 평균 ROE(%)")
        roe_text = f"10년 평균이 {roe_avg_for_text:.1f}%라서 " if roe_avg_for_text is not None else "10년 평균 ROE 자료가 없어 "
    checks = [(*c[:3], c[3].replace("{ROE판정}", roe_text), *c[4:]) for c in checks]
    failed = [f"{item}({value})" for kind, item, _, value, result in checks if result != PASS]
    if fixed_ok:
        verdict = f"고정 통과 — 목표주가 {target:,.0f}원(지금보다 {margin:+.1f}%)" + (f" · 감점: {'·'.join(tag_penalty)}" if tag_penalty else "")  # v4: 촉매 폐기(2026-09-27)
    elif fixed_only_ok:
        verdict = f"고정 통과, 제외 — {tag_reason}"
    else:
        verdict = "고정 탈락 — " + ", ".join(failed[:3])
    chart = _chart_table(daily, end)

    # 성장 감정사 — reference only (user decision 2026-09-26): what growth today's price assumes, beside
    # what the business actually did. It never changes 고정, the catalysts, the ranking or the sale.
    cap = number("시가총액(원)")
    net_cash = (number("순현금(억원)") or 0) * 1e8
    price_value = cap - net_cash if cap else None
    recent_oe = (number("오너어닝(최근 1년, 억원)") or 0) * 1e8
    average_oe = (number("오너어닝(10년 평균, 억원)") or 0) * 1e8
    need_recent, need_average = implied_growth(price_value, recent_oe), implied_growth(price_value, average_oe)
    history = statements.dropna(subset=["오너어닝(억원)"]) if len(statements) else statements
    past = None
    span = None
    if len(history) >= 3 and history["오너어닝(억원)"].iloc[0] > 0 and history["오너어닝(억원)"].iloc[-1] > 0:
        span = int(history["사업연도"].iloc[-1] - history["사업연도"].iloc[0])
        past = (history["오너어닝(억원)"].iloc[-1] / history["오너어닝(억원)"].iloc[0]) ** (1 / span) - 1 if span else None

    def pct(value: float | None) -> str:
        return "-" if value is None else f"연 {value * 100:.1f}%"

    # v4 파는 선(2026-09-27): 성장 감정사는 성장률이 할인율에 가까우면 값이 폭발해(영원무역홀딩스 94만 원) 폐기하고,
    # 보통 적정가(10년 평균 오너어닝 × 1.03 ÷ 0.07 + 순현금, 지배주주 몫)로 바꿈 — 목표가(사는 선)와 함께 보여 줌.
    from smartmoney.v4 import normal_fair_price, second_sell_price
    price_inputs = pd.Series({key: number(key) for key in (
        "오너어닝(10년 평균, 억원)", "오너어닝(최근 1년, 억원)", "현금 감정사 v3(%)", "시가총액(원)", "순현금(억원)",
        "현재종가(원)", "목표주가(원)")} | {"현재종가(원)": close, "시가총액(원)": cap, "목표주가(원)": target if target is not None and target > 0 else None})
    normal_price = normal_fair_price(price_inputs)  # v5 1차 매도가
    normal_margin = (normal_price / close - 1) * 100 if normal_price and close else None
    second_price = second_sell_price(price_inputs)  # v5 2차 매도가(오너어닝 수익률 4%)
    second_margin = (second_price / close - 1) * 100 if second_price and close else None
    # 지주회사 참고 NAV(지배주주 몫 90% 미만일 때만, 규칙엔 안 씀)
    nav_rows = []
    from smartmoney.v4 import _parent_share, holding_nav
    holding_share = _parent_share(pd.Series({key: number(key) for key in (
        "오너어닝(10년 평균, 억원)", "오너어닝(최근 1년, 억원)", "현금 감정사 v3(%)", "시가총액(원)", "순현금(억원)")}))
    if holding_share < 0.9 and cap and close:
        try:
            nav = holding_nav(code, api_key, year if REPORT_CODES[report_name] == "11011" else year - 1)
        except Exception:
            nav = None
        if nav:
            nav_price = close * nav["NAV"] / cap
            nav_rows.append(("참고", "지주회사 NAV (규칙엔 안 씀)",
                             "상장 자회사 시가 × 지분 + 비상장·해외 장부가 + 자체 순현금 — 비상장을 장부가로만 세어 낮게 나오기 쉬움",
                             f"{nav_price:,.0f}원 (지금보다 {(nav_price / close - 1) * 100:+.1f}%) — 상장 {nav['상장 자회사 시가'] / 1e8:,.0f}억, 비상장 {nav['비상장·해외 장부가'] / 1e8:,.0f}억, 현금 {nav['자체 순현금'] / 1e8:,.0f}억", ""))

    growth_years = int(history["사업연도"].iloc[-1] - history["사업연도"].iloc[0]) if len(history) >= 2 else None
    growth_label = f"과거 {growth_years}년 실제 성장" if past is not None and growth_years is not None else "과거 실제 성장"
    growth_period = f"재무 자료 중 첫해→마지막 해 ({growth_years}년)" if growth_years is not None else "오너어닝 자료가 3개 연도 이상 있을 때 계산"
    growth_rows = [
        ("참고", growth_label, growth_period,
         pct(past) + (f" ({int(history['사업연도'].iloc[0])}→{int(history['사업연도'].iloc[-1])})" if past is not None else ""), ""),
        ("참고", "지금 가격이 요구하는 성장", "지금 가격에 사서 연 10%를 벌려면 앞으로 10년 필요한 연 성장률",
         f"{pct(need_recent)} (작년 이익 기준)", ""),
    ]
    price_note = " · 규칙 값(세 가격이 모두 규칙으로 나오지 않음 — 공유용 글의 설명 참고)" if not _all_prices_rule_ok(target, normal_price, second_price, row.get("업종코드"), years_on_file) else ""
    summary = pd.DataFrame(
        [("결론", "", "", verdict, ""),
         ("기준", "기준일", "", f"{end:%Y-%m-%d} (그날까지 알 수 있던 자료만)", ""),
         ("기준", "현재가", "", f"{close:,.0f}원" if close else "-", ""),
         ("기준", "목표주가(두 감정사 중 낮은 쪽) = 추가 매수 중단 선", "", (f"{target:,.0f}원" if target else "-") + price_note, ""),
         ("기준", "v9 1차 매도가(보통 적정가) = 절반 매도", "10년 평균 오너어닝 × 약 14.7(할인율 10%·성장 3%) + 순현금, 지배주주 몫 반영",
          ("-" if normal_margin is None else f"{normal_price:,.0f}원 (지금보다 {normal_margin:+.1f}%)") + price_note, ""),
         ("기준", "v9 2차 매도가(버핏 선) = 나머지 절반 매도", "10년 평균 오너어닝 × 25(오너어닝 수익률 4%, 국채 금리대) + 순현금, 지배주주 몫 반영",
          ("-" if second_margin is None else f"{second_price:,.0f}원 (지금보다 {second_margin:+.1f}%)") + price_note, ""),
         *nav_rows,
         *checks,
         *growth_rows],
        columns=["구분", "항목", "기준", "값", "판정"],
    )
    out = g.DIAGNOSE_DIR / f"{name}_{end:%Y-%m-%d}기준.xlsx"  # one file per stock and day, replaced (user request)

    share_text = _share_text(name, end, close, target, normal_price, normal_margin, fixed_ok, failed, number,
                             years_on_file, optional, trading, str(row.get("업종코드") or ""), "영업흑자" in passed, checks, statements,
                             second_price, tag_note)

    def write(path: Path) -> None:
        _write_workbook(path, summary, statements, chart, fixed_ok, share_text)

    g.save_replacing(write, out)
    lines = [f"{name}({code}) {end:%Y-%m-%d}", verdict]
    if ai_options:
        if ai_options[0] == "skip":
            lines.append("AI 조언은 이번 종목 분석에서 건너뛰었습니다.")
        else:
            try:
                from smartmoney.ai_review import MODELS, ai_file_suffix, append_review_sheet

                provider, model_label = ai_options
                models = MODELS[provider]
                model = models.get(model_label, next(iter(models.values())))
                ai_source = row.to_dict()
                ai_source.update({"종목명": name, "종목코드": code, "기준일": f"{end:%Y-%m-%d}"})
                diagnostic_facts = {}
                for _, check in summary.iterrows():
                    item = str(check.get("항목") or "").strip()
                    if not item:
                        continue
                    for column, label in (("기준", "기준"), ("값", "값"), ("판정", "판정")):
                        value = check.get(column)
                        if pd.notna(value) and str(value).strip():
                            diagnostic_facts[f"종목 분석 · {item} · {label}"] = str(value)
                ai_source["검토용 추가 사실"] = diagnostic_facts
                history_fields = ("매출(억원)", "영업이익(억원)", "순이익(억원)", "영업이익률(%)", "ROE(%)",
                                  "영업활동현금흐름(억원)", "오너어닝(억원)")
                annual_rows = []
                if len(statements):
                    for _, annual_row in statements.sort_values("사업연도").tail(6).iterrows():
                        fiscal = int(annual_row["사업연도"])
                        fact = {"사업연도": fiscal}
                        for field in history_fields:
                            value = annual_row.get(field)
                            if pd.notna(value):
                                fact[f"{fiscal} {field}"] = round(float(value), 3)
                        annual_rows.append(fact)
                ai_source["검토용 연도별 재무"] = annual_rows
                failures = append_review_sheet(out, pd.DataFrame([ai_source]), provider, model)
                renamed = out.with_name(f"{out.stem}{ai_file_suffix(provider, model)}{out.suffix}")
                if renamed != out:
                    import os
                    try:
                        os.replace(out, renamed)
                        out = renamed
                    except OSError as rename_exc:
                        message = f"파일 이름에 AI 모델을 붙이지 못했습니다. 엑셀 파일을 닫고 다시 실행하세요: {rename_exc}"
                        g.log_error("종목 분석 AI 파일 이름 변경", RuntimeError(message))
                        lines.append(message)
                if failures:
                    lines.append(f"AI 조언 일부 실패: {len(failures)}건을 자료 부족으로 표시했습니다 ({provider} · {model_label}).")
                else:
                    lines.append(f"AI 조언 시트를 추가했습니다 ({provider} · {model_label}).")
            except Exception as exc:
                g.log_error("종목 분석 AI 검토", exc)
                lines.append(f"AI 조언 생략: {type(exc).__name__}: {exc}")
    return out, lines


def _write_workbook(out: Path, summary: pd.DataFrame, statements: pd.DataFrame, chart: pd.DataFrame, fixed_ok: bool,
                    share_text: list[str]) -> None:
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        summary.to_excel(writer, "진단 요약", index=False)
        pd.DataFrame({"공유용 글 (규칙에 맞춰 자동 작성, 그대로 복사해 쓰면 됨)": share_text}).to_excel(writer, "공유용 글", index=False)
        writer.sheets["공유용 글"].column_dimensions["A"].width = 100
        statements.to_excel(writer, "10년 재무", index=False)
        chart.to_excel(writer, "차트 자료", index=False)
        sheet = writer.sheets["진단 요약"]
        for column, width in (("A", 10), ("B", 28), ("C", 44), ("D", 70), ("E", 12)):
            sheet.column_dimensions[column].width = width
        for cells in sheet.iter_rows(min_row=1):
            for cell in cells:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        sheet["D2"].font = Font(bold=True, size=12)
        sheet["D2"].fill = PatternFill("solid", fgColor="E2EFDA" if fixed_ok else "FCE4D6")
        _charts(writer.book, writer.sheets["차트 자료"], len(chart), writer.sheets["10년 재무"], len(statements))


def _charts(book, data, rows: int, finance, years: int) -> None:
    """Price/averages, volume, 일목균형표 and flows from the 차트 자료 sheet; profits from 10년 재무."""
    sheet = book.create_sheet("차트", 1)
    header = {cell.value: cell.column for cell in data[1]}
    dates = Reference(data, min_col=header["날짜"], min_row=2, max_row=rows + 1)

    def line(title: str, names: list[str], anchor: str, height: float = 9, width: float = 26) -> None:
        chart = LineChart()
        chart.title, chart.height, chart.width = title, height, width
        for name in names:
            chart.add_data(Reference(data, min_col=header[name], min_row=1, max_row=rows + 1), titles_from_data=True)
        chart.set_categories(dates)
        chart.x_axis.number_format = "yy-mm"
        for series in chart.series:
            series.smooth = False
            series.graphicalProperties.line.width = 12000
        sheet.add_chart(chart, anchor)

    line("주가와 이동평균", ["종가", "10일선", "20일선", "60일선", "120일선"], "A1")
    volume = BarChart()
    volume.title, volume.height, volume.width = "거래량", 5, 26
    volume.add_data(Reference(data, min_col=header["거래량"], min_row=1, max_row=rows + 1), titles_from_data=True)
    volume.set_categories(dates)
    sheet.add_chart(volume, "A19")
    line("일목균형표 (선행스팬 사이가 구름)", ["종가", "전환선", "기준선", "선행스팬1", "선행스팬2", "후행스팬"], "A29")
    line("차트 기간 누적 순매수(억원)", ["외국인 누적 순매수(억원)", "기관 누적 순매수(억원)", "개인 누적 순매수(억원)"], "A47")
    if years:
        profit = BarChart()
        profit.title, profit.height, profit.width = "10년 영업이익·오너어닝(억원)", 8, 26
        head = {cell.value: cell.column for cell in finance[1]}
        for name in ("영업이익(억원)", "오너어닝(억원)"):
            profit.add_data(Reference(finance, min_col=head[name], min_row=1, max_row=years + 1), titles_from_data=True)
        profit.set_categories(Reference(finance, min_col=head["사업연도"], min_row=2, max_row=years + 1))
        sheet.add_chart(profit, "A65")


def _share_text(name, end, close, target, normal_price, normal_margin, fixed_ok, failed, number,
                years_on_file, optional, trading, industry, no_loss, checks, table=None, second_price=None, tag_note="") -> list[str]:
    """타인에게 보여 주기 좋은 글(2026-09-27 사용자 요청) — 숫자를 v9 규칙에 맞춰 문장으로. 사람이 쓰지 않고 규칙이 씀."""
    from smartmoney.v4 import POLICY, TECH

    def won(value):
        return "-" if value is None else f"{value:,.0f}원"

    roe_now, roe_avg = number("ROE(%)"), number("10년 평균 ROE(%)")
    per, pbr, debt = number("PER(배)"), number("PBR(배)"), number("부채비율(%)")
    op_margin, net_cash = number("10년 평균 영업이익률(%)"), number("순현금(억원)")
    oe_avg = number("오너어닝(10년 평균, 억원)")
    # 결론을 종목명 바로 다음 줄에(2026-10-04 사용자 요청)
    lines = [f"{name} ({end:%Y-%m-%d} 기준, 종가 {won(close)})", "",
             "[결론] 가치투자 기준을 모두 통과한 종목입니다." if fixed_ok else "[결론] 가치투자 기준을 통과하지 못했습니다.", ""]

    def versus(fair):  # 그 가격에 닿으려면 지금 주가가 얼마나 올라야/내려야 하나(2026-10-03 사용자 요청: 한 가지 양식으로 통일)
        change = (fair / close - 1) * 100
        return f"지금 주가가 {abs(change):.0f}% " + ("올라야 합니다." if change >= 0 else "내려야 합니다.")

    def fair_line(label, fair):  # 적정가가 0 이하면 '주가가 낮다'가 거꾸로 나오므로 따로 씀(2026-10-03 원익홀딩스 −2,599원)
        if fair <= 0:
            return f"- {label}: 계산할 수 없습니다 — 보수적으로 본 이익이 0 이하라 어떤 주가도 이 기준으론 비쌉니다."
        return f"- {label} {won(fair)} — {versus(fair)}"

    # 가격 세 개를 맨 위에(2026-10-03 사용자 요청): 사는 선 · 1차 매도가 · 2차 매도가
    price_lines = []
    # 금융업(증권·은행·보험 등, KSIC 64~66)은 이 방식의 평가 대상이 아님 — '자료 부족'으로 보이지 않게 이유를 밝힘(2026-10-04 SK증권)
    is_financial = _is_financial_code(str(industry or ""))
    # 3선은 통과 여부와 상관없이 항상 보여 달라(2026-10-04 사용자): 규칙대로(10년 오너어닝) 값이 없으면 ① 순이익 평균 기준 → ② 장부가(순자산) 기준 참고 값으로 채움.
    # 참고 값은 규칙 밖이고 판정·추천에는 안 씀. 순현금은 금융업만 0으로, 지배주주 몫은 100%로 가정.
    from smartmoney.v4 import reference_prices

    ni_ref = reference_prices(table, close, number("시가총액(원)"), 0.0 if is_financial else number("순현금(억원)"), number("PBR(배)"), column="순이익(억원)") if close else None
    book_ref = None
    if close and pbr is not None and pbr > 0:  # ② 장부가 기준: 1차 = 순자산 가치(PBR 1배), 2차 = 그레이엄 상한(PBR 1.5배), 사는 선 = 이익 감정사(RIM) 값, 없으면 장부가의 절반
        bps = close / pbr
        earn_pct = number("이익 감정사(%)")
        rim = close * (1 + earn_pct / 100) if earn_pct is not None and earn_pct > -99.9 else None
        buy_book = rim if rim and rim > 0 else bps * 0.5
        book_ref = {"buy": min(buy_book, bps), "first": bps, "second": bps * 1.5, "rim": bool(rim and rim > 0)}
    seven_short = years_on_file is not None and years_on_file < LONG_MIN_YEARS
    prices = [("사는 선(목표주가, 보수적으로 본 적정가)", "buy", target),
              ("1차 매도가(보통으로 본 적정가, 절반 매도)", "first", normal_price),
              ("2차 매도가(후하게 본 적정가, 이익 수익률 4%, 나머지 절반 매도)", "second", second_price)]
    rule_ok = {key: not is_financial and not seven_short and fair is not None and fair > 0
               for _, key, fair in prices}
    all_rule_ok = _all_prices_rule_ok(target, normal_price, second_price, industry, years_on_file)
    ni_all = bool(ni_ref and all((ni_ref.get(key) or 0) > 0 for _, key, _ in prices))
    book_all = bool(book_ref and all((book_ref.get(key) or 0) > 0 for _, key, _ in prices))
    common_ref = ni_ref if ni_all else book_ref if book_all else None
    used_marks: set[str] = set()
    whys: list[str] = []
    for label, key, fair in prices:
        if not close:
            continue
        if all_rule_ok:
            price_lines.append(fair_line(label, fair))
            continue
        reason = ""
        if not rule_ok[key]:
            recent_oe, avg_oe = number("오너어닝(최근 1년, 억원)"), number("오너어닝(10년 평균, 억원)")
            if is_financial:
                why = "금융업은 오너어닝(현금흐름)이 의미 없어 이 규칙의 대상이 아닙니다"
            elif seven_short:
                why = f"재무 자료가 {years_on_file:.0f}년뿐이라(최소 {LONG_MIN_YEARS}년 필요) 10년 평균 이익으로 가치를 매길 수 없습니다"
            elif key == "buy":
                if recent_oe is not None and recent_oe <= 0:
                    why = (f"사는 선은 최근 1년과 10년 평균 오너어닝 중 낮은 쪽으로 계산하는데, 최근 1년 오너어닝이 {recent_oe:,.0f}억 원(적자)이라 가치를 매기지 않습니다"
                           f"(10년 평균 {avg_oe or 0:,.0f}억 원)")
                else:
                    why = "보수적으로 본 이익(최근 1년과 10년 평균 오너어닝 중 낮은 쪽)이 0 이하이거나 이익 자료가 모자라 가치를 매기지 않습니다"
            else:
                why = "10년 평균 오너어닝이 0 이하이거나 이익 자료가 모자랍니다" if fair is None else "현금 감정사가 계산되지 않아(최근 1년 이익 적자 등) 주주 몫을 구하지 못했습니다"
            reason = why
            if why not in whys:
                whys.append(why)
        value, mark = None, ""
        if common_ref:
            value, mark = common_ref[key], "①" if common_ref is ni_ref else "②"
        elif ni_ref and (ni_ref.get(key) or 0) > 0:
            value, mark = ni_ref[key], "①"
        if value and value > 0:
            price_lines.append(fair_line(f"{label} {mark}", value))
            used_marks.add(mark)
        else:
            price_lines.append(f"- {label}: 계산할 수 없습니다 — {reason or '순이익·순자산(장부가)으로도 구할 수 없습니다(순자산이 0 이하 등)' }.")
    if used_marks:  # 참고 값 설명은 한 번만(중복 없이)
        legend = []
        if "①" in used_marks:
            legend.append(f"① 순이익 {ni_ref['years']}년 평균 기준")
        if "②" in used_marks:
            legend.append("② 장부가(순자산) 기준(1차 PBR 1배, 2차 PBR 1.5배, 사는 선은 이익 감정사 값 또는 장부가의 절반)")
        explanation = " — 규칙(10년 오너어닝)으로 계산되지 않아 쓴 참고 값(판정·추천 제외). 이유: " + " / ".join(whys) + "."
        if any(rule_ok.values()):
            explanation += " 세 가격은 서로 비교할 수 있게 같은 기준으로 맞췄습니다."
        price_lines.append("  ※ " + " · ".join(legend) + explanation)
    ref = ni_ref if (seven_short and not is_financial) else None  # 아래 '조심할 점'이 7년 미만 안내에 씀
    if price_lines:
        lines += ["[가격]", f"- 현재가 {won(close)}"] + price_lines
        if is_financial and "①" in used_marks:
            lines.append("- ※ 금융업은 오너어닝(현금흐름)이 의미 없어 순이익 평균으로 대신 계산한 **참고 값**입니다(순현금 0, 지배주주 몫 100% 가정, 판정·추천에는 안 씀).")
        lines.append("")
    growth_top = number("영업이익 증가율(%)")
    if growth_top is not None and growth_top <= -20:  # 맨 위 경고(2026-10-03): 연간 재무보다 최신 실적이 꺾이는 중
        lines += [f"⚠ 올해 누적 영업이익이 작년 같은 기간보다 {abs(growth_top):.0f}% 줄었습니다 — 최근 하락 확인 필요(아래 [조심할 점])", ""]
    # 조건마다 사람 말로(2026-09-27 사용자: 통과면 통과한 이유, 탈락이면 탈락한 이유)
    plain = {
        "연간 재무 자료": ("재무 자료가 {v} 있어 충분합니다(최소 7년).", "재무 자료가 {v}뿐이라 10년을 판단할 수 없습니다(최소 7년)."),
        "10년 영업적자 0년": (f"{years_on_file:.0f}년 동안 영업적자가 한 번도 없었습니다." if years_on_file and years_on_file < LONG_YEARS else "10년 동안 영업적자가 한 번도 없었습니다.",
                             f"{years_on_file:.0f}년 자료 중 영업적자가 난 해가 있습니다." if years_on_file and years_on_file < LONG_YEARS else "10년 안에 영업적자가 난 해가 있습니다."),
        "오너어닝 플러스": ("실제로 남긴 현금(오너어닝)이 거의 매년 플러스였습니다 — {v}.", "실제로 남긴 현금(오너어닝)이 마이너스인 해가 많았습니다 — {v}."),
        "선택 2개 이상": ("수익성·재무 건전성 3개 조건 중 2개 이상을 채웠습니다.\n    {v}", "수익성·재무 건전성 3개 조건 중 2개 이상을 채워야 하는데 부족합니다.\n    {v}"),
        "재무 주의 신호 없음": ("재무제표에 주의 신호가 없습니다.", "재무제표에 주의 신호가 있습니다 — {v}."),
        "거래대금": ("하루 거래대금이 {v} 수준이라 사고팔 만합니다(기준 5억 원).", "하루 거래대금이 {v} 수준이라 너무 적습니다(기준 5억 원)."),
        "현금 감정사": ("현금 기준으로 봐도 쌉니다(적정가보다 {v} 여유).", "현금 기준으로 보면 비쌉니다(적정가 대비 {v})."),
        "이익 감정사": ("이익 기준으로 봐도 쌉니다(적정가보다 {v} 여유).", "이익 기준으로 보면 비쌉니다(적정가 대비 {v})."),
        "사업 성격": ("사업 성격: {v}.", "{v} — 해외 법인·중국 기업이라 가치주에서 제외합니다."),
        "3년 이익 추세": ("영업이익이 계속 줄어드는 모양이 아닙니다(3년 전보다 낮아도 직전 해보다 올랐으면 회복으로 봅니다) — {v}.", "영업이익이 3년 전보다 낮고 직전 해보다도 낮습니다 — {v} — 계속 줄어드는 회사라 가치주에서 제외합니다."),
    }
    # 현금 감정사 −100%는 '비싸다'가 아니라 '가치를 매길 수 없어 0원으로 봄'이라는 뜻(2026-10-04 한국전력) — 문구를 사실대로
    _cash_v3 = number("현금 감정사 v3(%)")
    if _cash_v3 is not None and _cash_v3 <= -99.9:
        plain["현금 감정사"] = (plain["현금 감정사"][0], "현금 기준으로는 가치를 매길 수 없습니다 — 최근 1년과 10년 평균 중 낮은 쪽 오너어닝이 0 이하라 가치를 0원으로 봅니다(적정가 대비 -100%).")
    # 숫자 없이 '많았다' 같은 단정을 하지 않도록 몇 년 중 몇 년·어느 해인지 붙임(2026-09-27 외부 AI 지적)
    if table is not None and len(table) and "사업연도" in table:
        years = table["사업연도"].astype(int)
        ops = pd.to_numeric(table.get("영업이익(억원)"), errors="coerce")
        oes = pd.to_numeric(table.get("오너어닝(억원)"), errors="coerce")
        loss = years[ops <= 0].tolist()
        minus = years[oes <= 0].tolist()
        n = int(oes.notna().sum())
        missing = years[oes.isna()].tolist()
        plain["10년 영업적자 0년"] = (plain["10년 영업적자 0년"][0],
            f"{len(years)}년 중 영업적자가 난 해가 {len(loss)}년 있습니다({', '.join(map(str, loss))}).")
        plain["오너어닝 플러스"] = (
            f"실제로 남긴 현금(오너어닝)이 {n}년 중 {n - len(minus)}년 플러스였습니다(기준 80% 이상) — {{v}}.",
            f"실제로 남긴 현금(오너어닝)이 {n}년 중 {len(minus)}년 마이너스였습니다({', '.join(map(str, minus))}; 기준은 80% 이상 플러스) — {{v}}.")
        if missing:  # 계산 못 한 해가 있으면 규칙상 탈락 — '0년 마이너스, 평균 0억'으로 보이지 않게(2026-09-28 명신산업)
            plain["오너어닝 플러스"] = (plain["오너어닝 플러스"][0],
                f"실제로 남긴 현금(오너어닝)을 {len(years)}년 중 {len(missing)}년({', '.join(map(str, missing))}) 공시 자료가 모자라 "
                f"계산하지 못했습니다(규칙: 모든 해를 계산할 수 있어야 함). 계산된 {n}년은 {n - len(minus)}년 플러스.")
    if not years_on_file:
        plain["연간 재무 자료"] = (plain["연간 재무 자료"][0], "재무 자료가 없어 10년을 판단할 수 없습니다(최소 7년).")
    if trading is None:
        plain["거래대금"] = ("하루 거래대금 자료가 없습니다.", "하루 거래대금 자료가 없습니다.")
    good = [plain[item][0].format(v=value.replace(' / ', '\n    ')) for _, item, _, value, result in checks if item in plain and result == PASS]
    # 판단 불가(값을 못 셈)를 '비쌉니다'처럼 탈락 문구로 쓰지 않음(2026-09-28 명신산업 현금 감정사 '-')
    bad = [plain[item][1].format(v=value.replace(' / ', '\n    ')) if result == FAIL else f"{item}: 자료가 모자라 계산하지 못했습니다."
           for _, item, _, value, result in checks if item in plain and result != PASS]
    if is_financial:
        bad = ["금융업(증권·은행·보험 등)은 이 방식의 평가 대상이 아닙니다. 매출이 없고 재무제표 구조가 달라(현금흐름에 매매·운용 자산의 변동이 섞여 오너어닝이 의미가 없음) "
               "영업적자·오너어닝·감정사 판정을 하지 않습니다. 위 PER·PBR은 참고만 하세요."]
    if fixed_ok:
        lines += ["", "[통과한 이유]"] + [f"- {x}" for x in good]
    else:
        lines += ["", "[통과하지 못한 이유]"] + [f"- {x}" for x in bad]
    # 위 [통과한/통과하지 못한 이유]에 이미 나온 내용(영업적자·오너어닝·선택 조건 숫자)은 다시 쓰지 않음(2026-10-04 사용자: 중복 지우기)
    shown = {item for _, item, _, _, result in checks if item in plain and ((result == PASS) if fixed_ok else (result != PASS))}
    good_company = []
    if years_on_file and "10년 영업적자 0년" not in shown:
        good_company.append(f"- {years_on_file:.0f}년 재무를 봤고, " + ("그동안 영업적자가 한 번도 없었습니다." if no_loss else "그동안 영업적자가 난 해가 있습니다."))
    if roe_now is not None and roe_avg is not None:
        good_company.append(f"- ROE(자기자본이익률)는 최근 {roe_now:.1f}%, 10년 평균 {roe_avg:.1f}%입니다" + (" — 기준 10%를 넘습니다." if roe_avg >= 10 else "."))
    if op_margin is not None and "선택 2개 이상" not in shown:
        good_company.append(f"- 10년 평균 영업이익률 {op_margin:.1f}%" + (" (기준 7% 이상)." if op_margin >= 7 else "."))
    growth_now = number("영업이익 증가율(%)")  # 최근 보고서 누적 영업이익 ÷ 작년 같은 기간 − 1 (연간 재무보다 최신, 2026-10-03 사용자 요청: 최신 실적 경고)
    if growth_now is not None:
        good_company.append(f"- 올해 누적 영업이익은 작년 같은 기간보다 {growth_now:+.0f}%입니다(최근 보고서 기준).")
    if debt is not None and "선택 2개 이상" not in shown:
        good_company.append(f"- 부채비율 {debt:.0f}%" + (" — 빚이 적은 편입니다." if debt < 100 else "."))
    if oe_avg is not None and "오너어닝 플러스" not in shown:
        good_company.append(f"- 실제로 남긴 현금(오너어닝)은 10년 평균 {oe_avg:,.0f}억 원입니다.")
    if net_cash is not None and net_cash > 0:
        good_company.append(f"- 회사에 순현금 {net_cash:,.0f}억 원이 있습니다.")
    if good_company:
        lines += ["", "[좋은 회사인가]"] + good_company
    lines += ["", "[싼가]"]  # 현재가와 세 가격(사는 선·1차·2차)은 맨 위 [가격]으로 옮김(2026-10-03 사용자 요청)
    if per is not None:
        lines.append(f"- PER {per:.1f}배, PBR {pbr:.2f}배입니다." if pbr is not None else f"- PER {per:.1f}배입니다.")
    else:
        lines.append("- PER·PBR 자료가 없습니다.")
    oe_recent = number("오너어닝(최근 1년, 억원)")
    if oe_avg is not None and oe_recent is not None and oe_avg > 0 and oe_recent >= oe_avg * 2:
        lines.append(f"- 최근 1년 이익(오너어닝 {oe_recent:,.0f}억)이 10년 평균({oe_avg:,.0f}억)의 {oe_recent / oe_avg:.1f}배라, "
                     + ("PER이 낮아 보여도 " if per is not None and per < 15 else "")
                     + "평균 이익으로 보면 비쌉니다. 호황이 계속되면 싸고, 평균으로 돌아가면 비싼 가격입니다.")
    lines += ["", "[사고파는 기준]"]
    if not fixed_ok:  # 탈락 종목엔 사고파는 선이 의미 없음(2026-09-27)
        lines.append("- 금융업은 이 방식으로 사고파는 기준을 만들지 않았습니다(판단 대상 밖)." if is_financial
                     else "- 가치투자 기준을 통과하지 못해 사지 않습니다. 위의 '통과하지 못한 이유'가 풀리면 다시 봅니다.")
    elif close and normal_price and second_price and close >= second_price:
        lines.append(f"- 지금 주가가 이미 1차 매도가({won(normal_price)})와 2차 매도가({won(second_price)})를 모두 넘었습니다 — 새로 살 가격이 아닙니다.")
    elif close and normal_price and close >= normal_price:
        lines += [f"- 지금 주가가 이미 1차 매도가({won(normal_price)})를 넘었습니다 — 새로 살 가격이 아닙니다.",
                  f"- 2차 매도가 {won(second_price)}에 닿으면 남은 절반을 팝니다."]
    elif close and target and close >= target:
        lines += [f"- 목표주가 {won(target)}를 넘어 더 사지 않는 구간입니다.",
                  f"- 1차 매도가 {won(normal_price)}에 닿으면 절반, 2차 매도가 {won(second_price)}에 닿으면 나머지 절반을 팝니다."]
    else:
        lines += [f"- 목표주가 {won(target)} 아래에서만 사고, 넘으면 더 사지 않습니다.",
                  f"- 1차 매도가 {won(normal_price)}에 닿으면 절반, 2차 매도가 {won(second_price)}에 닿으면 나머지 절반을 팝니다. "
                  "주가가 떨어졌다는 이유만으로는 팔지 않습니다.",
                  "- 10년 흑자 같은 조건이 깨지면(회사가 나빠지면) 남은 것도 다시 판단합니다."]
    risks = []
    if industry[:2] in TECH:
        risks.append("이익이 경기·업황(게임은 흥행)에 크게 흔들릴 수 있는 기술·게임 업종입니다.")
    if industry[:2] in POLICY:
        risks.append("정부 정책(가격·수요 규제)의 영향을 받는 업종입니다.")
    from smartmoney.v4 import _parent_share
    share = _parent_share(pd.Series({key: number(key) for key in (
        "오너어닝(10년 평균, 억원)", "오너어닝(최근 1년, 억원)", "현금 감정사 v3(%)", "시가총액(원)", "순현금(억원)")}))
    cash_pct = number("현금 감정사 v3(%)")
    if share < 0.9 and cash_pct is not None and cash_pct > -99.9:  # 현금 감정사가 −100%(계산 불가)이면 지배주주 몫을 되풀 수 없어 0%로 나오므로 문구를 내지 않음
        risks.append(f"자회사 지분이 섞인 회사라 이익과 현금 중 약 {share * 100:.0f}%만 주주 몫으로 셌습니다(적정가에 반영됨).")
    if trading is not None and trading < 20e8:
        trading_text = f"{trading / 1e8:.1f}억 원" if trading >= 1e8 else "1억 원 미만"
        risks.append(f"하루 거래대금이 {trading_text} 수준이라 한 번에 많이 사고팔기 어렵습니다.")
    if tag_note:
        risks.append(tag_note)
    if ref and not is_financial and any(ref.get(k) for k in ("buy", "first", "second")):
        years_text = f"{years_on_file:.0f}년" if years_on_file else "없어"
        risks.append(f"재무 자료가 {years_text}뿐이라 규칙(10년, 최소 7년)으로는 판단하지 않습니다. [가격]의 숫자는 있는 {ref['years']}년 평균 이익으로 계산한 참고 값이고, 지배주주 몫은 100%로 가정했습니다. 상장한 지 얼마 안 돼 이익 흐름을 충분히 못 본 종목이라 크게 틀릴 수 있습니다.")
    if cash_pct is not None and cash_pct <= -99.9 and normal_price and normal_price > 0:
        risks.append("최근 1년 오너어닝이 적자라 현금 감정사와 규칙상 사는 선은 계산되지 않습니다. [가격]의 세 값은 표시된 기준의 참고 값이며, 참고 값 계산에서는 지배주주 몫을 100%로 가정했습니다.")
    if growth_now is not None and growth_now <= -20:  # 규칙은 연간 재무를 쓰므로 올해 꺾인 실적은 늦게 반영됨 — 경고만(규칙 변경 아님)
        risks.append(f"올해 누적 영업이익이 작년 같은 기간보다 {abs(growth_now):.0f}% 줄었습니다 — 연간 재무에는 아직 다 보이지 않는 최근 하락일 수 있으니 최근 분기 실적과 업황을 확인하세요.")
    # 숫자로 못 재는 부분은 사람이 확인하도록 문구를 붙임(경쟁 구도·고객·규제·시세는 자동으로 못 가져옴)
    to_check = {
        "기술게임형": "경쟁사와의 점유율·이용자 수·주요 고객과 신제품 주기를 최근 분기 실적 자료로 확인하세요(예: 플랫폼은 경쟁 서비스에 이용자를 뺏기는지).",
        "정책형": "규제·가격 정책(약가, 교육·건설 정책)이 바뀌고 있는지 확인하세요.",
        "시황형": "제품 시세(원자재·운임)와 업황 사이클에서 지금이 정점 쪽인지 확인하세요.",
        "계절경기형": "계절·경기 수요와 최근 분기 흐름이 이어지는지 확인하세요.",
    }
    for kind, text in to_check.items():
        if kind in (tag_note or "") or (kind == "기술게임형" and industry[:2] in TECH) or (kind == "정책형" and industry[:2] in POLICY):
            risks.append(f"직접 확인할 것({kind}): {text}")
    if risks:
        lines += ["", "[조심할 점]"] + [f"- {r}" for r in risks]
    lines += ["", "숫자는 금융감독원 전자공시(OpenDART) 재무와 그날 종가로 계산했습니다."]
    squeezed = []  # 빈 줄이 연달아 두 번 나오지 않게
    for line in lines:
        if line == "" and squeezed and squeezed[-1] == "":
            continue
        squeezed.append(line)
    return squeezed
