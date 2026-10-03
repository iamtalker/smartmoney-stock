"""규칙 v4 가치(후보, 2026-09-27 사용자와 정함) — v3 고정 통과 종목에서 순서와 사고파는 선만 바꿈.

- 고정: v3 그대로(고정 통과 = gui_excel.fixed_catalyst_frame의 결과).
- 촉매(수급·차트): 폐기.
- 순서: 저PER 순위 + 고ROE 순위의 합이 작은 순(PER ≤ 0 제외). 기술·게임·정책 업종이면서 10년 영업이익
  변동계수가 그날 고정 통과 중앙값보다 크면 뒤로(안정적이면 예외) → 최대 10개.
  꾸준함 감점(2026-10-03): 최근 12개월 ROE < 10년 평균 ROE, 분기 영업이익 편차(최근 3년 평균 변동계수)가
  그날 중앙값보다 크면(계절·테마를 탐) 각각 감점 1. 정렬 = 감점 수 → 순위 합 → PER 순위.
- 사는 선: 목표주가(두 감정사 중 낮은 쪽) — 넘으면 추가 매수 중단.
- 파는 선: 보통 적정가 = 10년 평균 오너어닝 × 지배주주 몫 × 1.03 ÷ 0.07 + 순현금 × 지배주주 몫(목표가보다 낮으면 목표가).
근거·검증: README '★★ v4 현황', 도구 order_test·stability_test·sell_line_test.
"""
from __future__ import annotations

import pandas as pd

TECH = {"26", "58", "62", "63"}          # 전자부품·컴퓨터, 출판(게임·소프트웨어), 프로그래밍, 정보서비스
POLICY = {"85", "21", "86", "41", "42", "68"}  # 교육, 의약품, 보건, 건설, 부동산 — 정부가 가격·수요를 쥔 업종
MAX_PICKS = 10
NORMAL_RATE, NORMAL_GROWTH = 0.10, 0.03
STRESS_MULTIPLE = 1.02 / (0.11 - 0.02)   # 현금 감정사 v3의 배수(valuation.STRESS_*)
SHEET = "v4 가치 추천"
GROUP = "v4 가치 추천"


def _parent_share(row: pd.Series) -> float:
    """현금 감정사 v3 = (보수적 이익 × 배수 + 순현금) × 지배주주 몫 ÷ 시총 − 1 에서 지배주주 몫을 되풀어 냄."""
    avg, recent = row.get("오너어닝(10년 평균, 억원)"), row.get("오너어닝(최근 1년, 억원)")
    cash_pct, cap = row.get("현금 감정사 v3(%)"), row.get("시가총액(원)")
    net = row.get("순현금(억원)") if pd.notna(row.get("순현금(억원)")) else 0.0
    if pd.isna(avg) or pd.isna(cash_pct) or not cap:
        return 1.0
    base = min(avg, recent) if pd.notna(recent) else avg
    whole = (base * STRESS_MULTIPLE + net) * 1e8
    share = (1 + cash_pct / 100) * cap / whole if whole > 0 else 1.0
    return min(max(share, 0.0), 1.0)


def normal_fair_price(row: pd.Series) -> float | None:
    avg, cap, close = row.get("오너어닝(10년 평균, 억원)"), row.get("시가총액(원)"), row.get("현재종가(원)")
    if pd.isna(avg) or avg <= 0 or not cap or not close:
        return None
    share = _parent_share(row)
    net = row.get("순현금(억원)") if pd.notna(row.get("순현금(억원)")) else 0.0
    worth = (avg * (1 + NORMAL_GROWTH) / (NORMAL_RATE - NORMAL_GROWTH) + net) * 1e8 * share
    price = close * worth / cap
    target = row.get("목표주가(원)")
    return max(price, target) if pd.notna(target) else price


def _variation(codes: list[str], api_key: str, annual_year: int, basis: dict[str, str]) -> dict[str, float | None]:
    """10년 영업이익 변동계수(표준편차 ÷ 평균), 저장된 재무에서."""
    from smartmoney.diagnose import _ten_years

    out = {}
    for code in codes:
        try:
            table = _ten_years(api_key, code, annual_year, basis.get(code, ""))
            ops = pd.to_numeric(table["영업이익(억원)"], errors="coerce").dropna() if len(table) else pd.Series(dtype=float)
            out[code] = ops.std() / ops.mean() if len(ops) >= 3 and ops.mean() > 0 else None
        except Exception:
            out[code] = None
    return out


SEASON_YEARS = 3  # 계절 편차를 재는 최근 사업연도 수


def _quarterly_operating(api_key: str, corp_code: str, year: int, fs_div: str) -> list[float] | None:
    """한 해의 분기별 영업이익(1Q, 2Q, 3Q, 4Q) — 누적 금액의 차이로 구함. 하나라도 없으면 None."""
    from smartmoney.analysis.opendart import _NoStatement, _fetch_statement_rows, _operating_income_items, _sum_field

    cumulative = []
    for code, field in (("11013", "thstrm_amount"), ("11012", "thstrm_add_amount"), ("11014", "thstrm_add_amount"), ("11011", "thstrm_amount")):
        try:
            items = _operating_income_items(_fetch_statement_rows(api_key, corp_code, year, code, fs_div))
        except _NoStatement:
            return None
        value = _sum_field(items, field, "thstrm_amount") if items else None
        if value is None:
            return None
        cumulative.append(value)
    return [cumulative[0]] + [cumulative[i] - cumulative[i - 1] for i in range(1, 4)]


def _seasonality(codes: list[str], api_key: str, annual_year: int, basis: dict[str, str]) -> dict[str, float | None]:
    """분기 영업이익의 계절 편차 = 같은 해 네 분기의 변동계수(표준편차 ÷ 평균)를 최근 SEASON_YEARS년 평균. 평균이 0 이하인 해는 뺌."""
    from smartmoney.analysis.opendart import CORP_CODE_PATH, load_corp_codes
    from smartmoney.analysis.opendart import FS_NAMES

    corps = load_corp_codes(api_key, CORP_CODE_PATH)
    out = {}
    for code in codes:
        corp = corps.get(code)
        fs_div = next((key for key, label in FS_NAMES.items() if label == basis.get(code, "")), "CFS")
        values = []
        for year in range(annual_year, annual_year - SEASON_YEARS, -1):
            try:
                quarters = _quarterly_operating(api_key, corp["corp_code"], year, fs_div) if corp else None
            except Exception:
                quarters = None
            series = pd.Series(quarters, dtype=float) if quarters else pd.Series(dtype=float)
            if len(series) == 4 and series.mean() > 0:
                values.append(series.std() / series.mean())
        out[code] = sum(values) / len(values) if len(values) >= 2 else None
    return out


def _roe_average(codes: list[str], api_key: str, annual_year: int, basis: dict[str, str]) -> dict[str, float | None]:
    """10년 평균 ROE(%) — 옛 결과 파일(v3 이전)엔 컬럼이 없어, 저장된 재무에서 같은 식(순이익 ÷ 자기자본)으로 구함."""
    from smartmoney.diagnose import _ten_years

    out = {}
    for code in codes:
        try:
            table = _ten_years(api_key, code, annual_year, basis.get(code, ""))
            roes = pd.to_numeric(table["ROE(%)"], errors="coerce").dropna() if len(table) else pd.Series(dtype=float)
            out[code] = roes.mean() if len(roes) else None
        except Exception:
            out[code] = None
    return out


def v4_frame(fixed: pd.DataFrame, api_key: str, annual_year: int, basis: dict[str, str]) -> pd.DataFrame:
    """고정 통과 전체(fixed_catalyst_frame 결과) → v4 순서·선을 붙인 전체 표(위에서 MAX_PICKS개가 추천)."""
    if fixed is None or fixed.empty:
        return pd.DataFrame()
    frame = fixed.copy()
    frame["종목코드"] = frame["종목코드"].astype(str).str.zfill(6)
    per = pd.to_numeric(frame.get("PER(배)"), errors="coerce")
    roe = pd.to_numeric(frame.get("ROE(%)"), errors="coerce")
    frame = frame.loc[per > 0].copy()
    frame["PER 순위"] = per.loc[frame.index].rank()
    frame["ROE 순위"] = roe.loc[frame.index].rank(ascending=False)
    frame["순위 합"] = frame["PER 순위"] + frame["ROE 순위"]
    industry = frame.get("업종코드", pd.Series("", index=frame.index)).astype(str).str[:2]
    frame["외부 영향 업종"] = industry.map(lambda c: "기술·게임" if c in TECH else ("정책" if c in POLICY else ""))
    cv = _variation(frame["종목코드"].tolist(), api_key, annual_year, basis)
    frame["영업이익 변동계수"] = frame["종목코드"].map(cv)
    median = frame["영업이익 변동계수"].median()
    frame["뒤로 보냄"] = (frame["외부 영향 업종"] != "") & (frame["영업이익 변동계수"] > median)
    if "10년 평균 ROE(%)" not in frame:
        frame["10년 평균 ROE(%)"] = frame["종목코드"].map(_roe_average(frame["종목코드"].tolist(), api_key, annual_year, basis))
    roe_avg = pd.to_numeric(frame["10년 평균 ROE(%)"], errors="coerce")
    frame["ROE 평균 밑"] = (roe < roe_avg).loc[frame.index].fillna(False)  # 이익이 꾸준하지 않다는 신호
    season = _seasonality(frame["종목코드"].tolist(), api_key, annual_year, basis)
    frame["분기 영업이익 편차"] = frame["종목코드"].map(season)
    frame["계절 탄다"] = frame["분기 영업이익 편차"] > frame["분기 영업이익 편차"].median()  # 자료 없으면 False
    frame["감점 수"] = frame["뒤로 보냄"].astype(int) + frame["ROE 평균 밑"].astype(int) + frame["계절 탄다"].astype(int)
    frame["보통 적정가(원)"] = frame.apply(normal_fair_price, axis=1)
    frame["보통 적정가까지(%)"] = (frame["보통 적정가(원)"] / frame["현재종가(원)"] - 1) * 100
    frame = frame.sort_values(["감점 수", "순위 합", "PER 순위"]).reset_index(drop=True)
    frame["순위"] = range(1, len(frame) + 1)
    return frame


SUMMARY = ["순위", "종목명", "종목코드", "시장", "현재종가(원)", "목표주가(원)", "저평가 여유(%)", "보통 적정가(원)",
           "보통 적정가까지(%)", "PER(배)", "ROE(%)", "PER 순위", "ROE 순위", "순위 합", "외부 영향 업종",
           "영업이익 변동계수", "뒤로 보냄", "ROE 평균 밑", "분기 영업이익 편차", "계절 탄다", "감점 수"]
GUIDE = ("v4 가치(후보): v3 고정 통과 종목을 저PER 순위 + 고ROE 순위 합으로 줄 세움(촉매 없음). 감점(기술·게임·정책 업종이면서 "
         "이익이 출렁임 / 최근 ROE가 10년 평균 밑 / 분기 이익이 계절을 탐)이 적은 종목이 먼저. 목표주가 = 추가 매수 중단 선, 보통 적정가 = 파는 선(10년 평균 오너어닝의 약 14.7배 + 순현금, "
         "지배주주 몫 반영). 주가 하락·시장 국면은 파는 이유가 아님 — 장기 조건 탈락(회사가 나빠짐)만.")


def holding_nav(code: str, api_key: str, annual_year: int) -> dict | None:
    """지주회사 참고 NAV(2026-09-27, 규칙엔 안 씀): 상장 자회사 시가 × 지분 + 비상장·해외 장부가 + 지주 자체(별도) 순현금.
    비상장 자회사는 장부가로만 세어 낮게 나오기 쉬움 — 목표가·보통 적정가와 나란히 참고만."""
    import json
    import urllib.parse
    import urllib.request

    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import CORP_CODE_PATH, _fetch_statement_rows, _net_cash, load_corp_codes

    corps = load_corp_codes(api_key, CORP_CODE_PATH)
    corp = corps.get(code, {}).get("corp_code")
    if not corp:
        return None
    query = urllib.parse.urlencode({"crtfc_key": api_key, "corp_code": corp, "bsns_year": str(annual_year), "reprt_code": "11011"})
    data = json.load(urllib.request.urlopen(f"https://opendart.fss.or.kr/api/otrCprInvstmntSttus.json?{query}", timeout=30))
    rows = data.get("list") or []
    if not rows:
        return None
    by_name = {str(v.get("corp_name", "")).replace(" ", ""): c for c, v in corps.items()}
    quotes = g._get_json(f"{g.PRICE_URL}/quotes.json")
    caps = {str(i.get("종목코드")).zfill(6): i.get("mrktTotAmt") for i in (quotes.get("rows") or quotes.get("data") or quotes.get("items") or [])}

    def num(text) -> float:
        text = str(text or "").replace(",", "").strip()
        return float(text) if text not in ("", "-") else 0.0

    listed = unlisted = 0.0
    for r in rows:
        name = str(r.get("inv_prm", "")).replace("㈜", "").replace("(주)", "").replace(" ", "")
        sub = by_name.get(name)
        if sub and caps.get(sub):
            listed += caps[sub] * num(r.get("trmend_blce_qota_rt")) / 100
        else:
            unlisted += num(r.get("trmend_blce_acntbk_amount"))
    try:
        cash = _net_cash(_fetch_statement_rows(api_key, corp, annual_year, "11011", "OFS")) or 0.0
    except Exception:
        cash = 0.0
    return {"상장 자회사 시가": listed, "비상장·해외 장부가": unlisted, "자체 순현금": cash, "NAV": listed + unlisted + cash}
