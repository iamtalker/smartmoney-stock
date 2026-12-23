"""하락장 검증 채점 — 2026-09-26 사전 등록 기준(README '하락장 검증 사전 등록')을 그대로 계산.

usage (프로젝트 폴더에서): PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/bear_score.py
읽기만 함: 가장 최근 결과 파일의 '성과 추적 상세'(추천·목표·기간 수익률)와 성과 추적과 같은 가격·지수 출처.
결과: 화면 요약 + output/검증/하락장_채점_실행….xlsx. 상장폐지 종목은 아직 없음(= '반영 전' 수치).
"""
from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.analysis.price import BASE_URL, _get_json
from smartmoney.analysis.tracking import _closes

ROOT = Path(__file__).resolve().parents[2]
RESULT_DIR = ROOT / "output" / "검증" / "기준일별"
FIRST, LAST = "2021-12-01", "2023-12-31"
GROUPS = {
    "v3 고정+촉매": "고정+촉매 추천 (3개월)",
    "고정 통과 전체": "비교군: 고정 통과 전체 (3개월)",
    "D 수급+ROE": "수급+ROE 추천 (3개월)",
    "A 수급만 상위10": "비교군: 수급만 상위 10 (3개월)",
}
PORTFOLIO_GROUPS = ("v3 고정+촉매", "고정 통과 전체")  # 목표주가가 있는 그룹만 '목표가 매도' 포트폴리오가 됨
HALF_COST = 0.25  # 왕복 0.5%: 살 때 0.25%, 팔 때 0.25%
DRAWS = 1000
INDEX_NAME = {"KOSPI": "코스피", "KOSDAQ": "코스닥", "코스피": "코스피", "코스닥": "코스닥"}  # 결과 파일은 한글 표기


def latest_detail() -> tuple[str, pd.DataFrame]:
    files = [p for p in RESULT_DIR.glob("스마트머니_분석_*~20*_실행*.xlsx")]
    path = max(files, key=lambda p: p.stat().st_mtime)
    full = ROOT / "output" / "성과추적상세.csv"  # 2026-09-27부터 전체 성과는 CSV(엑셀엔 최근 1년·주요 전략만)
    if full.exists() and full.stat().st_mtime >= path.stat().st_mtime - 600:
        detail = pd.read_csv(full, dtype={"종목코드": str}, encoding="utf-8-sig")
        path = full
    else:
        detail = pd.read_excel(path, sheet_name="성과 추적 상세", dtype={"종목코드": str})
    detail["기준일"] = detail["기준일"].astype(str).str[:10]
    detail["종목코드"] = detail["종목코드"].str.zfill(6)
    return path.name, detail


def period(day: str) -> str:
    return "2022 하락(2021-12~2022-12)" if day <= "2022-12-31" else "2023 반등(2023)"


def summary(frame: pd.DataFrame, days: list[str]) -> dict:
    """사전 등록 지표 — 기간 수익률은 성과 추적 값에서 비용 0.5% 차감."""
    if frame.empty:
        return {"추천 수": 0, "0종목 기준일": len(days)}
    has_target = frame["목표주가(원)"].notna()
    hit = frame["목표 도달일"].notna()
    hit12 = hit & (frame["도달까지 일수"] <= 365)
    missed = has_target & ~hit
    first = frame.sort_values("기준일").drop_duplicates("종목코드")
    first_target = first["목표주가(원)"].notna()
    return {
        "추천 수": len(frame),
        "종목 수(한 번만)": frame["종목코드"].nunique(),
        "0종목 기준일": len(set(days) - set(frame["기준일"])),
        "12개월 안 목표 도달률%": _pct(hit12[has_target]),
        "12개월 안 도달률%(종목 단위)": _pct((first["목표 도달일"].notna() & (first["도달까지 일수"] <= 365))[first_target]),
        "도달 일수 중앙": frame.loc[hit, "도달까지 일수"].median(),
        "1년 이상 미도달%": _pct((~hit12)[has_target]),
        "못 간 종목 결과 평균%": _mean(frame.loc[missed, "결과 수익률(%)"], cost=True),
        "3개월 −20% 이하%": _pct(frame["3개월 수익률(%)"].dropna() <= -20),
        "3개월 −20% 이하%(종목 단위)": _pct(first["3개월 수익률(%)"].dropna() <= -20),
        "3개월 평균%": _mean(frame["3개월 수익률(%)"], cost=True),
        "6개월 시장 대비 평균%p": _mean(frame["6개월 초과수익률(%)"], cost=True),
        "12개월 시장 대비 평균%p": _mean(frame["12개월 초과수익률(%)"], cost=True),
    }


def _pct(mask: pd.Series) -> float | None:
    return round(mask.mean() * 100, 1) if len(mask) else None


def _mean(values: pd.Series, cost: bool = False) -> float | None:
    values = values.dropna()
    return round(values.mean() - (2 * HALF_COST if cost else 0), 1) if len(values) else None


def random_ten(fixed_all: pd.DataFrame, seed: int = 20260926) -> float | None:
    """기준일마다 고정 통과 전체에서 10개(적으면 전부)를 뽑은 3개월 −20% 이하 비율, 1,000번 평균."""
    rng = random.Random(seed)
    by_day = [g["3개월 수익률(%)"].dropna().tolist() for _, g in fixed_all.groupby("기준일")]
    if not any(by_day):
        return None
    rates = []
    for _ in range(DRAWS):
        picked = [value for returns in by_day for value in rng.sample(returns, min(10, len(returns)))]
        rates.append(sum(value <= -20 for value in picked) / len(picked) * 100)
    return round(sum(rates) / len(rates), 1)


def index_series() -> dict[str, pd.Series]:
    raw = _get_json(f"{BASE_URL}/market_index_history.json").get("series", {})
    out = {}
    for name, series in raw.items():
        rows = [(pd.Timestamp(str(day)[:10]), float(close)) for day, close in series.get("rows", []) if day and close]
        out[name] = pd.Series(dict(rows)).sort_index()
    return out


SELL_METHODS = (
    "목표가 매도(v3)",
    "절반 매도(나머지 계속 보유)",
    "목표 후 고점 대비 −15%",
    "6개월 미도달이면 매도",
    "고정 깨질 때까지 보유(근사)",
    "목표가 절반 + 성장 감정사 가격 나머지",
    "성장 감정사 가격에 전부 매도",
    "절반 목표가 + 성장가 뒤 고점 −5%",
    "절반 목표가 + 성장가 뒤 고점 −10%",
    "절반 목표가 + 고점 −10% 또는 60일선 이탈",
    "절반 목표가 + 고점 −20% 또는 60일선 이탈",
    "절반 목표가 + 60일선 이탈만",
    "끝까지 보유(참고)",
)


def sell_path(method: str, path: pd.Series, target: float | None, fixed_out: pd.Timestamp | None,
              growth: float | None = None, after_sale: str = "현금",
              index_path: pd.Series | None = None) -> pd.Series:
    """한 종목의 가치(기준가=1, 살 때·팔 때 비용 0.25%씩). 팔면 그 값으로 고정(현금 0%)."""
    keep = 1 - HALF_COST / 100
    held = path * keep
    reached = path[path >= target].index if target is not None else []
    hit = reached[0] if len(reached) else None

    def sell_at(day):
        out = held.copy()
        sale_value = path.loc[day] * keep * keep
        if after_sale == "지수" and index_path is not None:
            out.loc[day:] = sale_value * index_path.loc[day:] / index_path.loc[day]
        else:
            out.loc[day:] = sale_value
        return out

    if method == "목표가 매도(v3)":
        return sell_at(hit) if hit is not None else held
    if method == "절반 매도(나머지 계속 보유)":
        return (sell_at(hit) + held) / 2 if hit is not None else held
    if method == "목표 후 고점 대비 −15%":
        if hit is None:
            return held
        after = path.loc[hit:]
        fall = after[after <= after.cummax() * 0.85].index
        return sell_at(fall[0]) if len(fall) else held
    if method == "6개월 미도달이면 매도":
        limit = path.index[0] + timedelta(days=182)
        if hit is not None and hit <= limit:
            return sell_at(hit)
        cut = path.loc[limit:].index
        return sell_at(cut[0]) if len(cut) else held
    if method == "목표가 절반 + 성장 감정사 가격 나머지":
        if hit is None:
            return held
        # 성장 감정사 가격이 목표주가보다 낮거나 없으면 나머지 절반도 목표가에서 팖(더 기다릴 근거 없음)
        second = hit
        if growth is not None and growth > target:
            later = path.loc[hit:]
            reached_growth = later[later >= growth].index
            second = reached_growth[0] if len(reached_growth) else None
        return (sell_at(hit) + (sell_at(second) if second is not None else held)) / 2
    if method.startswith("절반 목표가 + "):
        if hit is None:
            return held
        after = path.loc[hit:]
        if method.startswith("절반 목표가 + 성장가 뒤"):
            # 사용자안: 나머지는 성장 감정사 가격에 닿은 뒤부터 고점 대비 −5%/−10% 트레일링
            drop = 0.05 if "−5%" in method else 0.10
            line = growth if growth is not None and growth > target else target
            start = after[after >= line].index
            if not len(start):
                return (sell_at(hit) + held) / 2
            watch = after.loc[start[0]:]
            out = watch[watch <= watch.cummax() * (1 - drop)].index
        else:
            # 메타안: 나머지는 목표가 뒤 추세로만 — 고점 대비 −X% 또는 60일선 하향 이탈(먼저 오는 것)
            full = path.copy()
            ma60 = full.rolling(60, min_periods=40).mean().loc[hit:]
            below = after[(after < ma60) & (after.index > hit)].index
            if "60일선 이탈만" in method:
                out = below
            else:
                drop = 0.10 if "−10%" in method else 0.20
                trail = after[after <= after.cummax() * (1 - drop)].index
                out = sorted(set(below[:1]) | set(trail[:1]))
        second = out[0] if len(out) else None
        return (sell_at(hit) + (sell_at(second) if second is not None else held)) / 2
    if method == "지정 선에 닿으면 전부 매도":
        # 전략 엔진(2026-10-04): 사용자가 정한 매도선(growth 자리)에 처음 닿는 날 판다. 사는 선(target)과 무관 — 사는 선이 없거나 선보다 커도 매도선을 그대로 씀.
        reached_line = path[path >= growth].index if growth is not None else []
        return sell_at(reached_line[0]) if len(reached_line) else held
    if method == "성장 감정사 가격에 전부 매도":
        # 목표가(비관적 적정가)는 '그만 사는 선', 파는 선은 성장 감정사(낙관적 적정가). 없으면 목표가.
        line = growth if growth is not None and target is not None and growth > target else target
        reached_line = path[path >= line].index if line is not None else []
        return sell_at(reached_line[0]) if len(reached_line) else held
    if method == "고정 깨질 때까지 보유(근사)":
        cut = path.loc[fixed_out:].index if fixed_out is not None else []
        return sell_at(cut[0]) if len(cut) else held
    return held  # 끝까지 보유


def held_with_exit(path: pd.Series, line: float | None, base: float, rules: dict,
                   after_sale: str = "현금", index_path: pd.Series | None = None) -> pd.Series:
    """한 매도 몫의 가치(기준가=1, 비용 0.25%×2): 매도선·보유일·손절·추적손절 중 가장 먼저 걸리는 날 팔고 그 값으로 고정(현금 0%)."""
    from smartmoney.strategy_exit import sale_index

    keep = 1 - HALF_COST / 100
    ratio = (line / base) if line and line == line else None
    idx = sale_index(path.values, 1.0, ratio, rules)
    held = path * keep
    if idx is not None:
        held = held.copy()
        sale_value = path.iloc[idx] * keep * keep
        if after_sale == "지수" and index_path is not None:
            held.iloc[idx:] = sale_value * index_path.iloc[idx:] / index_path.iloc[idx]
        else:
            held.iloc[idx:] = sale_value
    return held


def fixed_exit(code: str, start: str, fixed_by_day: dict[str, set[str]]) -> pd.Timestamp | None:
    """산 뒤 처음으로 '고정 통과 전체' 명단에서 빠진 기준일(명단이 있는 기준일만 봄 — 근사)."""
    for day in sorted(fixed_by_day):
        if day > start and code not in fixed_by_day[day]:
            return pd.Timestamp(day)
    return None


def portfolio(frame: pd.DataFrame, indexes: dict[str, pd.Series], price_cache: dict,
              method: str = SELL_METHODS[0], fixed_by_day: dict[str, set[str]] | None = None,
              growth_by_pick: dict[tuple[str, str], float] | None = None,
              second_line_by_pick: dict[tuple[str, str], float] | None = None,
              weighted_lines: list[tuple[float, dict]] | None = None, exit_rules: dict | None = None,
              after_sale: str = "현금") -> dict:
    """매달 같은 금액(1)을 그달 추천에 나눠 산다. after_sale="현금"은 매도 뒤 가치 고정, "지수"는 해당 시장 지수에 재투자.
    시장 = 같은 날 같은 금액으로 종목의 시장 지수를 사서 계속 보유. 시간가중 수익률로 최대 낙폭·회복.
    second_line_by_pick을 주면(2026-10-03) 종목마다 절반은 growth_by_pick 선에서, 나머지 절반은 이 선에서 파는 것으로 셈.
    weighted_lines를 주면(2026-10-04, 전략 엔진) [(비중, {(기준일, 종목코드): 가격}), ...]의 선마다 그 비중만큼을 그 선에 닿을 때 팖(비중의 합 1).
    지수 재투자 비용은 반영하지 않는다."""
    if after_sale not in ("현금", "지수"):
        raise ValueError("after_sale은 '현금' 또는 '지수'여야 합니다.")
    calendar = indexes["코스피"].loc[FIRST:].index
    value = pd.Series(0.0, index=calendar)
    market = pd.Series(0.0, index=calendar)
    flows = pd.Series(0.0, index=calendar)
    skipped, finals = [], []
    for day, picks in frame.groupby("기준일"):
        start = pd.Timestamp(day)
        rows = []
        for row in picks.rename(columns={"기준가(원)": "base", "목표주가(원)": "target"}).itertuples():
            if row.종목코드 not in price_cache:
                price_cache[row.종목코드] = _closes(row.종목코드)
            closes, breaks = price_cache[row.종목코드]
            later = [b for b in breaks if pd.Timestamp(b) > start]
            if not closes or any(getattr(b, "ratio", None) is None for b in later) or pd.isna(row.base):
                skipped.append(f"{day} {row.종목명}")
                continue
            series = pd.Series({pd.Timestamp(d): c for d, c in closes}).sort_index()
            for b in later:  # 분할·병합 뒤 가격을 산 날의 단위로(기준가·매도선은 그대로)
                series.loc[series.index >= pd.Timestamp(b)] /= b.ratio
            rows.append((row, series))
        if not rows:
            continue  # 0종목 달: 그달 돈은 현금으로 남음(시장 쪽도 같은 날 사지 않음 — 같은 금액 비교)
        # 비중: 'weight' 열이 있으면 그 비율로(비교군 '싼 만큼 더 많이'), 없으면 같은 금액
        weights = [getattr(row, "weight", 1.0) for row, _ in rows]
        weights = [w if w == w and w > 0 else 0.0 for w in weights]
        total = sum(weights) or len(rows)
        first_day = calendar[calendar >= start][0]
        flows.loc[first_day] += 1
        for (row, closes), weight in zip(rows, weights):
            share = (weight / total) if sum(weights) else 1 / len(rows)
            path = closes.reindex(calendar, method="ffill").loc[first_day:] / row.base
            target = row.target / row.base if pd.notna(row.target) else None
            out = fixed_exit(row.종목코드, day, fixed_by_day) if fixed_by_day else None
            growth = (growth_by_pick or {}).get((day, row.종목코드))
            index = indexes.get(INDEX_NAME.get(str(row.시장), "코스피"), indexes["코스피"])
            level = index.reindex(calendar, method="ffill").loc[first_day:]
            if exit_rules:  # 청산 규칙(보유일·손절·추적손절, 전략 엔진 2026-10-04) — 매도선이 있으면 선에 닿는 날도 후보
                held = sum(w * held_with_exit(path, ln.get((day, row.종목코드)), row.base, exit_rules,
                                              after_sale, level) for w, ln in (weighted_lines or [(1.0, {})]))
            elif weighted_lines:
                held = 0.0
                for w, ln, *line_method in weighted_lines:
                    sell_method = line_method[0] if line_method else method
                    line = ln.get((day, row.종목코드))
                    held += w * sell_path(sell_method, path, target, out,
                                          (line / row.base) if line else None,
                                          after_sale, level)
            else:
                held = sell_path(method, path, target, out, growth / row.base if growth else None,
                                 after_sale, level)
                second = (second_line_by_pick or {}).get((day, row.종목코드))
                if second_line_by_pick is not None and second:
                    held = (held + sell_path(method, path, target, out, second / row.base,
                                             after_sale, level)) / 2
            value.loc[first_day:] += held * share
            finals.append(held.iloc[-1] - 1)
            market.loc[first_day:] += level / level.iloc[0] * share
    return {"포트폴리오": _drawdown(value, flows), "시장": _drawdown(market, flows), "가격 없음·분할로 뺀 추천": skipped,
            "종목 평균 결과%(지금까지)": round(sum(finals) / len(finals) * 100, 1) if finals else None}


def growth_prices(days: list[str], sheet_name: str = "고정+촉매 추천") -> dict[tuple[str, str], float]:
    """기준일마다 v3 추천 종목의 성장 감정사 적정주가(diagnose와 같은 공식, 재무는 캐시만).
    작년 오너어닝이 과거 10년 실제 성장률(0~30%)로 10년 더 크고 이후 3%, 할인율 10%, + 순현금.
    지배주주 몫은 결과 파일에 없어 1로 둠(종목 분석 화면과 같음)."""
    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import REPORT_CODES, load_api_key
    from smartmoney.diagnose import GROWTH_CAP, _ten_years, growth_value

    api_key = load_api_key(g.DART_KEY_PATH)
    prices = {}
    for day in days:
        files = list(RESULT_DIR.glob(f"스마트머니_분석_*~{day.replace('-', '')}_실행*.xlsx"))
        if not files:
            continue
        path = max(files, key=lambda f: f.stat().st_mtime)
        picks = pd.read_excel(path, sheet_name=sheet_name, header=1, dtype={"종목코드": str})
        basis = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str})
        basis = dict(zip(basis["종목코드"].str.zfill(6), basis["재무제표 기준"]))
        year, report = g.latest_report_default(datetime.strptime(day, "%Y-%m-%d"))
        annual_year = year - 1 if REPORT_CODES[report] != "11011" else year
        for row in picks.dropna(subset=["종목코드"]).itertuples(index=False):
            values = dict(zip(picks.columns, row))
            code = str(values["종목코드"]).zfill(6)
            cap, close = values.get("시가총액(원)"), values.get("현재종가(원)")
            recent = (values.get("오너어닝(최근 1년, 억원)") or 0) * 1e8
            net_cash = (values.get("순현금(억원)") if pd.notna(values.get("순현금(억원)")) else 0) * 1e8
            history = _ten_years(api_key, code, annual_year, str(basis.get(code) or ""))
            history = history.dropna(subset=["오너어닝(억원)"]) if len(history) else history
            if len(history) < 3 or not cap or not close or recent <= 0:
                continue
            first, last = history["오너어닝(억원)"].iloc[0], history["오너어닝(억원)"].iloc[-1]
            span = int(history["사업연도"].iloc[-1] - history["사업연도"].iloc[0])
            if first <= 0 or last <= 0 or not span:
                continue
            used = min(max((last / first) ** (1 / span) - 1, 0.0), GROWTH_CAP)
            worth = growth_value(recent, used) + net_cash
            prices[(day, code)] = close * worth / cap
    return prices


def result_file(day: str) -> Path | None:
    files = list(RESULT_DIR.glob(f"스마트머니_분석_*~{day.replace('-', '')}_실행*.xlsx"))
    return max(files, key=lambda f: f.stat().st_mtime) if files else None


def rescore_targets(frame: pd.DataFrame, price_cache: dict) -> pd.DataFrame:
    """목표주가가 바뀐 추천의 도달일·일수·결과 수익률을 종가로 다시 셈(성과 추적과 같은 방식)."""
    frame = frame.copy()
    for index, row in frame.iterrows():
        code, start = row["종목코드"], pd.Timestamp(row["기준일"])
        if code not in price_cache:
            price_cache[code] = _closes(code)
        closes, _ = price_cache[code]
        series = pd.Series({pd.Timestamp(d): c for d, c in closes}).sort_index().loc[start + timedelta(days=1):]
        base, target = row["기준가(원)"], row["목표주가(원)"]
        reached = series[series >= target] if pd.notna(target) and len(series) else series.iloc[0:0]
        if len(reached):
            frame.loc[index, ["목표 도달일", "도달까지 일수", "결과 수익률(%)"]] = [
                reached.index[0].strftime("%Y-%m-%d"), (reached.index[0] - start).days, (reached.iloc[0] / base - 1) * 100]
        else:
            frame.loc[index, ["목표 도달일", "도달까지 일수"]] = [None, None]
            frame.loc[index, "결과 수익률(%)"] = (series.iloc[-1] / base - 1) * 100 if len(series) else None
    return frame


def half_cash_group(detail: pd.DataFrame, price_cache: dict) -> tuple[pd.DataFrame, list[str]]:
    """비교군 '순현금 50% 인정': 현금 감정사에서 순현금(+일 때만)을 절반만 셈 → 고정 통과·목표주가 다시.
    지배주주 몫은 결과 파일에 없어 1로 근사. 순서는 v3와 같은 촉매 순서, 최대 10개."""
    fixed = detail[detail["그룹"] == GROUPS["고정 통과 전체"]]
    kept, dropped = [], []
    for day, rows in fixed.groupby("기준일"):
        path = result_file(day)
        if path is None:
            continue
        sheet = pd.read_excel(path, sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        sheet["종목코드"] = sheet["종목코드"].str.zfill(6)
        sheet = sheet.set_index("종목코드")
        for _, row in rows.sort_values("순위").iterrows():
            info = sheet.loc[row["종목코드"]] if row["종목코드"] in sheet.index else None
            if info is None:
                continue
            net = info.get("순현금(억원)")
            cut = 0.5 * net * 1e8 / info["시가총액(원)"] * 100 if pd.notna(net) and net > 0 else 0.0
            cash = info["현금 감정사(%)"] - cut
            if cash <= 0:
                dropped.append(f"{day} {row['종목명']}")
                continue
            new = row.copy()
            close = info["현재종가(원)"]
            new["목표주가(원)"] = min(close * (1 + cash / 100), info["이익 적정주가(원)"])
            kept.append(new)
    frame = pd.DataFrame(kept)
    if frame.empty:
        return frame, dropped
    frame = frame.groupby("기준일", group_keys=False).head(10)
    return rescore_targets(frame, price_cache), dropped


def stages(days: list[str], detail: pd.DataFrame) -> pd.DataFrame:
    """기준일별 단계별 후보 수와 업종 쏠림(v3 추천 안에서 가장 많은 업종의 비율)."""
    rows = []
    v3 = detail[detail["그룹"] == GROUPS["v3 고정+촉매"]]
    for day in days:
        path = result_file(day)
        if path is None:
            continue
        value = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
        long_ok = value["장기 통과"].astype(str).isin(["True", "true", "1", "통과"])
        cash_ok = long_ok & (pd.to_numeric(value["현금 감정사 v3(%)"], errors="coerce") > 0)
        picks = v3[v3["기준일"] == day]
        codes = value.set_index(value["종목코드"].str.zfill(6))["업종코드"]
        industries = picks["종목코드"].map(codes).fillna("?").str[:2]
        top = industries.value_counts()
        rows.append({
            "기준일": day,
            "재무 평가 종목(시총 1,000억↑)": len(value),
            "금융업(적용 불가)": int(value["장기 체크(10년)"].astype(str).str.contains("금융").sum()),
            "장기 조건 통과": int(long_ok.sum()),
            "+ 현금 감정사 > 0": int(cash_ok.sum()),
            "고정 통과(최종)": int((detail[(detail["그룹"] == GROUPS["고정 통과 전체"]) & (detail["기준일"] == day)]).shape[0]),
            "v3 추천": len(picks),
            "가장 많은 업종(KSIC 앞 2자리)": f"{top.index[0]} {top.iloc[0]}/{len(picks)}" if len(top) else "",
        })
    return pd.DataFrame(rows)


def late_filings(v3: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """정정 재무 누수 민감도: v3 추천이 읽은 보고서(최신 분·반기 + 사업보고서 0·2·5·8년 전) 중
    접수번호 날짜(앞 8자리)가 기준일보다 뒤인 것 — 그날엔 볼 수 없었던 정정·지연 제출본."""
    import gzip
    import json

    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import CORP_CODE_PATH, REPORT_CODES, _statement_cache_path, load_api_key, load_corp_codes

    corps = load_corp_codes(load_api_key(g.DART_KEY_PATH), CORP_CODE_PATH)
    rows = []
    for day, picks in v3.groupby("기준일"):
        path = result_file(day)
        basis = {}
        if path is not None:
            value = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str})
            basis = dict(zip(value["종목코드"].str.zfill(6), value["재무제표 기준"].astype(str)))
        year, report_name = g.latest_report_default(datetime.strptime(day, "%Y-%m-%d"))
        code = REPORT_CODES[report_name]
        annual = year if code == "11011" else year - 1
        reports = ([(year, code, "최신 분·반기")] if code != "11011" else []) + [
            (annual - back, "11011", "사업보고서" if back == 0 else f"사업보고서 {back}년 전") for back in (0, 2, 5, 8)]
        for pick in picks.itertuples():
            corp = corps.get(pick.종목코드)
            if not corp:
                continue
            divs = ["OFS", "CFS"] if "별도" in basis.get(pick.종목코드, "") else ["CFS", "OFS"]
            for report_year, report_code, label in reports:
                for fs in divs:
                    file = _statement_cache_path(corp["corp_code"], report_year, report_code, fs)
                    if not file.exists():
                        continue
                    data = json.loads(gzip.decompress(file.read_bytes()))
                    items = data.get("list") or []
                    if not items:
                        continue
                    filed = str(items[0].get("rcept_no", ""))[:8]
                    rows.append({"기준일": day, "종목명": pick.종목명, "보고서": f"{report_year} {label}",
                                 "접수일": filed, "기준일 뒤 접수": filed > day.replace("-", "")})
                    break
    table = pd.DataFrame(rows)
    if table.empty:
        return table, {}
    late = table[table["기준일 뒤 접수"]]
    main = late[late["보고서"].str.contains("최신|사업보고서$", regex=True)]
    return late, {
        "읽은 보고서": len(table),
        "기준일 뒤 접수": len(late),
        "그중 최신 보고서(판정에 가장 큰 영향)": len(main),
        "영향 받은 추천(기준일·종목)": late[["기준일", "종목명"]].drop_duplicates().shape[0],
        "v3 추천 수": len(v3),
    }


def low_volatility_group(v3: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """비교군 '영업이익 변동성 필터'(2026-09-27, 결과 보기 전에 정함): 기준일마다 장기 조건 통과 전 종목의
    10년 영업이익 변동계수(표준편차 ÷ 평균) 상위 25%를 v3 추천에서 뺌. 재무는 캐시만(종목 분석과 같은 10년 표)."""
    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import REPORT_CODES, load_api_key
    from smartmoney.diagnose import _ten_years

    api_key = load_api_key(g.DART_KEY_PATH)
    memo: dict[tuple[str, int], float | None] = {}

    def variation(code: str, annual_year: int, basis: str) -> float | None:
        if (code, annual_year) not in memo:
            table = _ten_years(api_key, code, annual_year, basis)
            values = pd.to_numeric(table["영업이익(억원)"], errors="coerce").dropna() if len(table) else pd.Series(dtype=float)
            memo[(code, annual_year)] = values.std() / values.mean() if len(values) >= 3 and values.mean() > 0 else None
        return memo[(code, annual_year)]

    kept, dropped = [], []
    for day, picks in v3.groupby("기준일"):
        path = result_file(day)
        if path is None:
            continue
        value = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str})
        value["종목코드"] = value["종목코드"].str.zfill(6)
        passed = value[value["장기 통과"].astype(str).isin(["True", "true", "1"])]
        year, report = g.latest_report_default(datetime.strptime(day, "%Y-%m-%d"))
        annual = year if REPORT_CODES[report] == "11011" else year - 1
        cvs = {row.종목코드: variation(row.종목코드, annual, str(row.재무제표_기준))
               for row in passed.rename(columns={"재무제표 기준": "재무제표_기준"}).itertuples()}
        known = pd.Series({k: v for k, v in cvs.items() if v is not None})
        cut = known.quantile(0.75) if len(known) >= 4 else None
        for _, row in picks.iterrows():
            cv = cvs.get(row["종목코드"])
            if cut is not None and cv is not None and cv > cut:
                dropped.append(f"{day} {row['종목명']}({cv:.2f}>{cut:.2f})")
            else:
                kept.append(row)
    return pd.DataFrame(kept), dropped


def after_target(frame: pd.DataFrame, price_cache: dict) -> dict:
    """목표에 도달해 판 종목이 그 뒤 12개월 동안 더 오른 만큼(판 가격 대비) — 목표가 매도의 기회비용."""
    gains = []
    for row in frame[frame["목표 도달일"].notna()].rename(columns={"목표 도달일": "hit_day"}).itertuples():
        closes, _ = price_cache.get(row.종목코드) or _closes(row.종목코드)
        series = pd.Series({pd.Timestamp(d): c for d, c in closes}).sort_index()
        sold = pd.Timestamp(str(row.hit_day)[:10])
        later = series.loc[sold + timedelta(days=365):]
        if sold in series.index and len(later):
            gains.append(later.iloc[0] / series.loc[sold] - 1)
    if not gains:
        return {}
    gains_sorted = sorted(gains)
    return {
        "도달 후 12개월 추가 수익 평균%": round(sum(gains) / len(gains) * 100, 1),
        "중앙%": round(gains_sorted[len(gains) // 2] * 100, 1),
        "더 오른 비율%": round(sum(g > 0 for g in gains) / len(gains) * 100, 1),
        "종목 수(추천 단위)": len(gains),
    }


def _drawdown(value: pd.Series, flows: pd.Series) -> dict:
    """들어온 돈을 뺀 시간가중 지수로 최대 낙폭, 그 바닥에서 이전 고점 회복까지 걸린 날."""
    nav, level, previous = [], 1.0, None
    for day in value.index:
        if previous and previous > 0:
            level *= (value[day] - flows[day]) / previous
        if value[day] > 0:
            previous = value[day]
            nav.append((day, level))
    if not nav:
        return {}
    nav = pd.Series(dict(nav))
    # 사전 등록 기준은 하락장 기간의 낙폭: 2023년 말까지의 최대 낙폭, 회복은 그 뒤까지 따라가 셈
    within = nav.loc[:LAST]
    drawdown = within / within.cummax() - 1
    trough = drawdown.idxmin()
    peak_day = within.loc[:trough].idxmax()
    back = nav.loc[trough:][nav.loc[trough:] >= nav[peak_day]]
    return {
        "최대 낙폭%(2023년 말까지)": round(drawdown.min() * 100, 1),
        "고점일": peak_day.date(), "바닥일": trough.date(),
        "회복 일수(바닥→고점 회복)": (back.index[0] - trough).days if len(back) else "미회복",
        "누적 수익%(2023년 말)": round((within.iloc[-1] - 1) * 100, 1),
        "최대 낙폭%(지금까지)": round((nav / nav.cummax() - 1).min() * 100, 1),
        "누적 수익%(지금까지)": round((nav.iloc[-1] - 1) * 100, 1),
    }



def portfolio_reinvest(days, picks, indexes, price_cache, start, n, installment=False, sell_mode="A", survivors=None, business_survivors=None):
    """v9 sale proceeds reinvestment simulation (optional analysis mode)."""
    from smartmoney.portfolio_reinvest import portfolio_reinvest as run
    return run(days, picks, indexes, price_cache, start, n, installment, sell_mode=sell_mode, survivors=survivors, business_survivors=business_survivors)

def main() -> None:
    name, full = latest_detail()
    detail = full[(full["기준일"] >= FIRST) & (full["기준일"] <= LAST)]
    days = sorted(detail["기준일"].unique())
    print(f"자료: {name} — 기준일 {len(days)}개 ({days[0]} ~ {days[-1]}), 상장폐지 반영 전")
    sheets = {}
    for label, frames in {
        "전체": {k: detail[detail["그룹"] == v] for k, v in GROUPS.items()},
        **{p: {k: detail[(detail["그룹"] == v) & (detail["기준일"].map(period) == p)] for k, v in GROUPS.items()}
           for p in sorted({period(d) for d in days})},
    }.items():
        period_days = [d for d in days if label == "전체" or period(d) == label]
        table = pd.DataFrame({k: summary(f, period_days) for k, f in frames.items()})
        table.loc["3개월 −20% 이하% 무작위10(1,000번)", "고정 통과 전체"] = random_ten(frames["고정 통과 전체"])
        sheets[f"지표 {label}"[:31]] = table
        print(f"\n== {label}\n{table.to_string()}")

    indexes, cache, rows = index_series(), {}, []
    for label in PORTFOLIO_GROUPS:
        result = portfolio(detail[detail["그룹"] == GROUPS[label]].reset_index(drop=True), indexes, cache)
        for side in ("포트폴리오", "시장"):
            rows.append({"그룹": label, "쪽": side, **result[side]})
        if result["가격 없음·분할로 뺀 추천"]:
            print(f"({label} 포트폴리오에서 뺀 추천: {', '.join(result['가격 없음·분할로 뺀 추천'])})")
    drawdowns = pd.DataFrame(rows)
    sheets["최대 낙폭·회복"] = drawdowns
    print(f"\n== 포트폴리오(매달 같은 금액, 목표가 매도, 현금 0%) vs 시장\n{drawdowns.to_string(index=False)}")

    fixed_all = full[full["그룹"] == GROUPS["고정 통과 전체"]]
    fixed_by_day = {day: set(g["종목코드"]) for day, g in fixed_all.groupby("기준일")}
    fixed_by_day.update({day: set() for day in full["기준일"].unique() if day not in fixed_by_day})
    v3 = detail[detail["그룹"] == GROUPS["v3 고정+촉매"]].reset_index(drop=True)
    sells = []
    growth = growth_prices(sorted(v3["기준일"].unique()))
    v3_targets = dict(zip(zip(v3["기준일"], v3["종목코드"]), v3["목표주가(원)"]))
    above = sum(1 for key, price in growth.items() if pd.notna(v3_targets.get(key)) and price > v3_targets[key])
    print(f"(성장 감정사 가격: v3 추천 {len(v3)}건 중 {len(growth)}건 계산, 그중 목표주가보다 높은 것 {above}건)")
    for method in SELL_METHODS:
        result = portfolio(v3, indexes, cache, method, fixed_by_day, growth)
        sells.append({"매도 방식": method, **result["포트폴리오"], "종목 평균 결과%(지금까지)": result["종목 평균 결과%(지금까지)"]})
    sells = pd.DataFrame(sells).drop(columns=["고점일", "바닥일"])
    sheets["매도 방식 비교(v3)"] = sells
    print(f"\n== 매도 방식 비교(v3 추천, 규칙 변경 아님)\n{sells.to_string(index=False)}")
    half, dropped = half_cash_group(detail, cache)
    if not half.empty:
        half_table = pd.DataFrame({
            "v3": summary(v3, days),
            "순현금 50% 인정": summary(half, days),
        })
        result = portfolio(half.reset_index(drop=True), indexes, cache)
        for key, value in result["포트폴리오"].items():
            if key not in ("고점일", "바닥일"):
                half_table.loc[f"포트폴리오 {key}", "순현금 50% 인정"] = value
        base = portfolio(v3, indexes, cache)
        for key, value in base["포트폴리오"].items():
            if key not in ("고점일", "바닥일"):
                half_table.loc[f"포트폴리오 {key}", "v3"] = value
        sheets["순현금 50% 비교"] = half_table
        print(f"\n== 비교군: 순현금 50% 인정 (빠진 추천 {len(dropped)}건: {', '.join(dropped[:8])}{' …' if len(dropped) > 8 else ''})\n{half_table.to_string()}")
    steady, noisy = low_volatility_group(v3)
    if not steady.empty:
        steady_table = pd.DataFrame({"v3": summary(v3, days), "영업이익 변동성 상위 25% 제외": summary(steady, days)})
        for label_, frame_ in (("v3", v3), ("영업이익 변동성 상위 25% 제외", steady.reset_index(drop=True))):
            for key, value in portfolio(frame_, indexes, cache)["포트폴리오"].items():
                if key not in ("고점일", "바닥일"):
                    steady_table.loc[f"포트폴리오 {key}", label_] = value
        sheets["영업이익 변동성 비교"] = steady_table
        print(f"\n== 비교군: 영업이익 변동성 상위 25% 제외 (빠진 추천 {len(noisy)}건: {', '.join(noisy[:8])}{' …' if len(noisy) > 8 else ''})\n{steady_table.to_string()}")
    stage_table = stages(days, detail)
    sheets["단계별 후보·업종"] = stage_table
    print(f"\n== 기준일별 단계별 후보 수·업종 쏠림\n{stage_table.to_string(index=False)}")
    late, late_summary = late_filings(v3)
    sheets["정정 재무 누수 점검"] = late if not late.empty else pd.DataFrame([{"결과": "기준일 뒤 접수 보고서 없음"}])
    print(f"\n== 정정 재무 누수 점검: {late_summary}")
    if not late.empty:
        print(late.to_string(index=False))
    extra = after_target(v3, cache)
    sheets["목표 도달 후 12개월"] = pd.DataFrame([extra])
    print(f"\n== 목표가에 판 뒤 12개월: {extra}")

    out = ROOT / "output" / "검증" / f"하락장_채점_{days[0][:7]}~{days[-1][:7]}_실행{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    with pd.ExcelWriter(out) as writer:
        for sheet, table in sheets.items():
            table.to_excel(writer, sheet_name=sheet, index=sheet.startswith("지표") or sheet in ("순현금 50% 비교", "영업이익 변동성 비교"))
    print(f"\n저장: {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
