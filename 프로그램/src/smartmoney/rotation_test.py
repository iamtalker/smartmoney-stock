"""1등 종목 2차 매도가 회전과 시작점별 비교군 (2026-11-18)."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney import strategy as S
from smartmoney.bear_score import HALF_COST, index_series, result_file, _closes
from smartmoney.strategy_backtest import available_days

ROOT = Path(__file__).resolve().parents[2]
LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
END = pd.Timestamp("2026-09-30")
KEEP = 1 - HALF_COST / 100


def metrics(nav: pd.Series) -> tuple[float | None, float | None]:
    nav = nav.dropna()
    if len(nav) < 2 or nav.iloc[0] <= 0:
        return None, None
    years = (nav.index[-1] - nav.index[0]).days / 365.25
    cagr = (nav.iloc[-1] / nav.iloc[0]) ** (1 / years) - 1 if years else 0
    mdd = (nav / nav.cummax() - 1).min()
    return round(cagr * 100, 1), round(mdd * 100, 1)


def distribution(values: list[float | None]) -> dict[str, float | None]:
    vals = pd.Series([v for v in values if v is not None], dtype=float)
    if vals.empty:
        return {"중앙값": None, "최저": None, "최고": None}
    return {"중앙값": round(float(vals.median()), 1), "최저": round(float(vals.min()), 1), "최고": round(float(vals.max()), 1)}


def daily_paths(codes: set[str]) -> dict[str, tuple[pd.Series, list]]:
    out = {}
    for j, code in enumerate(sorted(codes), 1):
        try:
            raw, breaks = _closes(code)
            series = pd.Series(dict((pd.Timestamp(day), float(price)) for day, price in raw)).sort_index()
            series = series.loc[:END]
        except Exception:
            series, breaks = pd.Series(dtype=float), []
        out[code] = (series, [pd.Timestamp(b) for b in breaks])
        if j % 100 == 0:
            print(f"가격 {j}/{len(codes)}", flush=True)
    return out


def equal_universe(days: list[str]) -> pd.DataFrame:
    """002와 같은 거래 가능 모집단(기준일 시총 1,000억·20일 거래대금 5억)."""
    rows = []
    for n, day in enumerate(days, 1):
        valuation, supply = S.read_result(result_file(day))
        ctx = S.make_context(valuation, datetime.strptime(day, "%Y-%m-%d").date(), supply=supply)
        frame = ctx.base
        frame = frame[(frame["시총"] >= 1000) & (frame["거래대금20"] >= 5) & frame["현재가"].notna()]
        rows.extend({"기준일": day, "종목코드": str(r.종목코드).zfill(6), "시장": str(r.시장),
                     "기준가": float(r.현재가)} for r in frame.itertuples())
        print(f"모집단 {n}/{len(days)}: {day}, {len(frame)}종목", flush=True)
    return pd.DataFrame(rows)


def market_hold(start: pd.Timestamp, cal: pd.DatetimeIndex, series: pd.Series) -> pd.Series:
    sub = cal[cal >= start]
    level = series.reindex(sub, method="ffill")
    if level.empty or pd.isna(level.iloc[0]) or level.iloc[0] <= 0:
        return pd.Series(dtype=float)
    return (level / level.iloc[0]).rename("nav")


def equal_weight_hold(start: pd.Timestamp, cal: pd.DatetimeIndex, group: pd.DataFrame,
                      prices: dict[str, tuple[pd.Series, list]]) -> tuple[pd.Series, int, int]:
    sub = cal[cal >= start]
    paths = []
    population = len(group)
    for r in group.itertuples():
        code = str(r.종목코드).zfill(6)
        series, breaks = prices[code]
        if not len(series) or any(b > start for b in breaks):
            continue
        path = series.reindex(sub, method="ffill") / float(r.기준가)
        if path.notna().any():
            paths.append(path)
    if not paths:
        return pd.Series(dtype=float), population, 0
    frame = pd.concat(paths, axis=1)
    # 002 bear_score.portfolio가 가격 없음·분할을 제외한 뒤 동일가중한다.
    nav = frame.mean(axis=1, skipna=True).ffill()
    nav.iloc[0] *= KEEP  # 동일가중 포트폴리오의 매수 비용
    return nav, population, len(paths)


def s0_monthly(start: pd.Timestamp, cal: pd.DatetimeIndex, picks: pd.DataFrame,
               prices: dict[str, tuple[pd.Series, list]]) -> tuple[pd.Series, int, int]:
    """v9 S0: 매월 10종목에 동일 금액 적립, 009의 매도 비중·청산 규칙 적용."""
    sub = cal[cal >= start]
    cohort_values = pd.Series(0.0, index=sub)
    cash_flows = pd.Series(0.0, index=sub)
    buy_days = 0
    count = 0
    for day, group in picks[picks["기준일"].ge(start.strftime("%Y-%m-%d"))].groupby("기준일", sort=True):
        first = pd.Timestamp(day)
        first = sub[sub >= first][0] if len(sub[sub >= first]) else None
        if first is None:
            continue
        usable = []
        for _, r in group.iterrows():
            code = str(r["종목코드"]).zfill(6)
            series, breaks = prices[code]
            base = float(r["기준가(원)"])
            if len(series) and base > 0 and not any(b > pd.Timestamp(day) for b in breaks):
                usable.append((r, code, series, base))
        if not usable:
            continue
        buy_days += 1
        cash_flows.loc[first] += 1.0
        share = 1.0 / len(usable)
        for r, code, series, base in usable:
            path = series.reindex(sub[sub >= first], method="ffill") / base
            ret = pd.Series(0.0, index=path.index)
            # Each half position follows its own sell line, as in strategy_backtest.
            for line in (r.get("매도1", np.nan), r.get("매도2", np.nan)):
                if pd.notna(line) and float(line) > base:
                    ratio = float(line) / base
                    hit = (path >= ratio) & (path.index > first)
                else:
                    ratio, hit = np.nan, pd.Series(False, index=path.index)
                if hit.any():
                    hit_day = hit[hit].index[0]
                    ret.loc[:hit_day - pd.Timedelta(days=1)] += path.loc[:hit_day - pd.Timedelta(days=1)] * .5 * KEEP
                    ret.loc[hit_day:] += .5 * float(path.loc[hit_day]) * KEEP * KEEP
                else:
                    ret += .5 * path * KEEP
            # Add this cohort's daily marked value; each monthly contribution is one unit.
            cohort_values.loc[first:] += ret.reindex(sub[sub >= first]).fillna(0) * share
            count += 1
    # Build the time-weighted index, removing each month's contribution before daily return is applied.
    nav = []
    level = 1.0
    previous = None
    for day in sub:
        if previous is not None and previous > 0:
            level *= max(cohort_values.loc[day] - cash_flows.loc[day], 0.0) / previous
        if cohort_values.loc[day] > 0:
            previous = cohort_values.loc[day]
            nav.append((day, level))
    return pd.Series(dict(nav), dtype=float), buy_days, count


def rotation(start: pd.Timestamp, cal: pd.DatetimeIndex, events: list[tuple[pd.Timestamp, pd.Series]],
             prices: dict[str, tuple[pd.Series, list]], indexes: dict[str, pd.Series]) -> tuple[pd.Series, list[dict]]:
    """한 종목 전액 매수, 2차 매도가에서 전량 매도, 다음 유효 추천일에 현금으로 재매수."""
    cash, units, code, line = 100.0, 0.0, None, None
    buyday = buyprice = None
    no_line = False
    event_i = 0
    nav, trades = [], []
    for day in cal[cal >= start]:
        # A day's recommendation is actionable only after that day has passed.
        # Thus, if the held stock hits its line on a recommendation date, its
        # newly published first pick is skipped and the following date is next.
        while event_i < len(events) and events[event_i][0] <= day:
            ed, row = events[event_i]
            event_i += 1
            if code is not None or cash <= 0:
                continue
            code = str(row["종목코드"]).zfill(6)
            series, _ = prices[code]
            bought = series.asof(day)
            if pd.isna(bought) or bought <= 0:
                code = None
                continue
            cash *= KEEP
            units = cash / bought
            cash = 0.0
            buyday, buyprice = day, float(bought)
            target = row.get("매도2")
            line = float(target) if pd.notna(target) and float(target) > bought else None
            no_line = line is None
        # Sell at today's close; any re-entry waits for a later recommendation date.
        if code:
            series, _ = prices[code]
            px = series.asof(day)
            if pd.notna(px) and line is not None and px >= line and day > buyday:
                proceeds = units * px * KEEP
                trades.append({"종목코드": code, "산 날": buyday.date(), "판 날": day.date(),
                               "보유 거래일": int(len(cal[(cal >= buyday) & (cal <= day)]) - 1),
                               "수익률%": round((proceeds / 100 - 1) * 100, 1), "이유": "2차 매도가"})
                cash, units, code, line = proceeds, 0.0, None, None
        if code:
            series, _ = prices[code]
            px = series.asof(day)
            value = units * px if pd.notna(px) else 0.0
        else:
            value = cash
        nav.append((day, value / 100.0))
    if code:
        series, _ = prices[code]
        px = series.asof(END)
        proceeds = units * px * KEEP if pd.notna(px) else 0.0
        trades.append({"종목코드": code, "산 날": buyday.date(), "판 날": "미매도(끝까지 보유)",
                       "보유 거래일": int(len(cal[(cal >= buyday) & (cal <= END)]) - 1),
                       "수익률%": round((proceeds / 100 - 1) * 100, 1),
                       "이유": "2차 매도가 없음/기준가 이하" if no_line else "끝까지 보유"})
    return pd.Series(dict(nav), dtype=float), trades


def main() -> None:
    days, skipped = available_days()
    days = [d for d in days if "2020-04" <= d[:7] <= "2024-12"]
    starts = [pd.Timestamp(d) for d in days]
    all_days, _ = available_days()
    fixed = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    fixed["종목코드"] = fixed["종목코드"].str.zfill(6)
    fixed = fixed[fixed["기준일"].isin(all_days)].copy()
    fixed = fixed.sort_values(["기준일", "종목코드"], kind="stable")
    # Use immutable 009 ranking order for the one-pick rotation; v9 output's original order is preserved by sort stability in the snapshot.
    snap = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    snap["종목코드"] = snap["종목코드"].str.zfill(6)
    groups = {d: g for d, g in snap.groupby("기준일", sort=False)}
    equal = equal_universe(days)
    codes = set(fixed["종목코드"].astype(str)) | set(equal["종목코드"].astype(str))
    prices = daily_paths(codes)
    indexes = {k: v.loc[v.index <= END] for k, v in index_series().items()}
    cal = indexes["코스피"].loc["2020-04-01":END].index
    rows, trades_earliest = [], []
    for start in starts:
        key = start.strftime("%Y-%m-%d")
        events = []
        for day, group in groups.items():
            if day >= key and len(group):
                events.append((pd.Timestamp(day), group.iloc[0]))
        events.sort(key=lambda x: x[0])
        nav, trades = rotation(start, cal, events, prices, indexes)
        cagr, mdd = metrics(nav)
        hits = [t for t in trades if t["이유"] == "2차 매도가"]
        holds = [int(t["보유 거래일"]) for t in trades if t.get("보유 거래일") is not None]
        longest = max((t for t in trades if t.get("보유 거래일") is not None), key=lambda t: t["보유 거래일"], default=None)
        # KOSPI buy-and-hold benchmark.
        kospi = market_hold(start, cal, indexes["코스피"])
        kc, km = metrics(kospi)
        # Same-date 002 universe, all equally weighted and held through END.
        universe = equal[equal["기준일"] == key]
        eqnav, population, used = equal_weight_hold(start, cal, universe, prices)
        ec, em = metrics(eqnav)
        # S0 monthly contributions from the fixed v9 recommendation snapshot.
        cpicks = fixed[fixed["기준일"] >= key]
        s0nav, s0days, s0count = s0_monthly(start, cal, cpicks, prices)
        sc, sm = metrics(s0nav)
        rows.append({"시작 기준일": key, "회전 현금 CAGR%": cagr, "회전 현금 MDD%": mdd,
                     "코스피 CAGR%": kc, "코스피 MDD%": km, "동일가중 CAGR%": ec, "동일가중 MDD%": em,
                     "v9 S0 CAGR%": sc, "v9 S0 MDD%": sm, "회전 매도 횟수": len(hits),
                     "회전 진입 횟수": len(trades), "평균 보유 거래일": round(float(np.mean(holds)), 1) if holds else None,
                     "최장 보유 종목코드": longest.get("종목코드") if longest else None,
                     "최장 보유 거래일": longest.get("보유 거래일") if longest else None,
                     "종료 보유 종목코드": next((t["종목코드"] for t in trades if t["이유"] == "끝까지 보유"), None),
                     "2차 매도가 도달%": round(len(hits) / len(trades) * 100, 1) if trades else None,
                     "동일가중 모집단": population, "동일가중 가격 사용": used, "v9 S0 매수 기준일": s0days, "v9 S0 추천건": s0count})
        if start == starts[0]:
            trades_earliest = trades
        print(f"시작 {key}: 회전 {cagr}/{mdd}; KOSPI {kc}/{km}; 동일가중 {ec}/{em}; S0 {sc}/{sm}", flush=True)

    table = pd.DataFrame(rows)
    fields = {"회전 현금 CAGR%": "회전 현금 CAGR", "회전 현금 MDD%": "회전 현금 MDD",
              "코스피 CAGR%": "코스피 CAGR", "코스피 MDD%": "코스피 MDD",
              "동일가중 CAGR%": "동일가중 CAGR", "동일가중 MDD%": "동일가중 MDD",
              "v9 S0 CAGR%": "v9 S0 CAGR", "v9 S0 MDD%": "v9 S0 MDD"}
    summary = {label: distribution(table[col].tolist()) for col, label in fields.items()}
    summary["시작점 수"] = len(table)
    summary["연도 2020 추천 건수"] = int(fixed[fixed["기준일"].str.startswith("2020-")].shape[0])
    summary["연도 2021-04-30 추천 건수"] = int(fixed[fixed["기준일"] == "2021-04-30"].shape[0])
    summary["A 구간 추천 건수"] = int(fixed[fixed["기준일"].between("2020-04-29", "2021-11-30")].shape[0])
    summary["A 구간 유효 매수일"] = int(fixed[fixed["기준일"].between("2020-04-29", "2021-11-30")]["기준일"].nunique())
    hit_count = int((table["회전 매도 횟수"]).sum())
    entry_count = int((table["회전 진입 횟수"]).sum())
    hold_values = table["평균 보유 거래일"].dropna()
    summary["회전 매도 횟수 중앙값"] = round(float(table["회전 매도 횟수"].median()), 1)
    summary["회전 평균 보유 거래일 중앙값"] = round(float(hold_values.median()), 1) if len(hold_values) else None
    summary["회전 최장 보유 거래일 최대"] = int(table["최장 보유 거래일"].max()) if table["최장 보유 거래일"].notna().any() else None
    summary["전체 시작점 합산 2차 도달률%"] = round(hit_count / entry_count * 100, 1) if entry_count else None
    out_csv = LOG / "1등회전_시작점별_2026-11-18.csv"
    trades_csv = LOG / "1등회전_거래내역_2026-11-18.csv"
    summary_json = LOG / "1등회전_요약_2026-11-18.json"
    table.to_csv(out_csv, index=False, encoding="utf-8-sig")
    pd.DataFrame(trades_earliest).to_csv(trades_csv, index=False, encoding="utf-8-sig")
    summary_json.write_text(pd.Series(summary).to_json(force_ascii=False, indent=2), encoding="utf-8")
    print(table.describe(include="all").to_string(), flush=True)
    print(f"기준선 009: 기준일 75, 추천 537, A={summary['A 구간 추천 건수']}건, 2020={summary['연도 2020 추천 건수']}건, 2021-04-30={summary['연도 2021-04-30 추천 건수']}건", flush=True)
    print(f"SUMMARY {summary_json}", flush=True)
    print(f"OUTPUT {out_csv}", flush=True)
    print(f"TRADES {trades_csv}", flush=True)


if __name__ == "__main__":
    main()
