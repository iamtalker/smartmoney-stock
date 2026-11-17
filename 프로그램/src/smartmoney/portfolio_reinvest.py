"""v9 추천 매도대금 재투자 시뮬레이션 (009 고정 기준선)."""
from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

BUY_COST = 0.0025
SELL_COST = 0.0025


@dataclass
class Lot:
    code: str
    units: float
    line1: float
    line2: float
    sold1: bool = False
    sold2: bool = False


def _series(closes) -> pd.Series:
    return pd.Series({pd.Timestamp(d): float(c) for d, c in closes}).sort_index()


def _cagr(initial: float, final: float, elapsed_days: int) -> float:
    if initial <= 0 or final <= 0 or elapsed_days <= 0:
        return float("nan")
    return ((final / initial) ** (365.2425 / elapsed_days) - 1) * 100


def _drawdown(nav: pd.Series) -> float:
    nav = nav[nav > 0]
    if nav.empty:
        return float("nan")
    return float(((nav / nav.cummax()) - 1).min() * 100)


def _simulate(days: list[str], picks: pd.DataFrame, indexes: dict[str, pd.Series],
              price_cache: dict, start: str, n: int, installment: bool = False,
              index_mode: bool = False) -> dict:
    """daily close model; one account unit for lump sum, TWR units for installments."""
    calendar = indexes["코스피"].loc[pd.Timestamp(start):].index
    if not len(calendar):
        return {}
    calendar = calendar[calendar <= pd.Timestamp("2026-09-30")]
    if not len(calendar):
        return {}
    by_day = {str(day): group.head(n)
              for day, group in picks.groupby("기준일", sort=False)}
    # Price paths are fixed to the standard end date and aligned to trading sessions.
    paths = {code: _series(data[0]).loc[:calendar[-1]].reindex(calendar, method="ffill").to_numpy(dtype=float)
             for code, data in price_cache.items()}
    reference_days = [d for d in days if start <= d <= str(calendar[-1].date())]
    ref_sessions = {d: calendar[calendar >= pd.Timestamp(d)][0] for d in reference_days
                    if len(calendar[calendar >= pd.Timestamp(d)])}
    session_refs = {}
    for day, session in ref_sessions.items():
        session_refs.setdefault(session, []).append(day)

    cash = 0.0 if installment else 1.0
    lots: list[Lot] = []
    nav_unit = 1.0
    nav_points, gross_values, cash_values, holdings_counts = [], [], [], []
    buy_count = 0
    previous_total = None
    for session_idx, session in enumerate(calendar):
        # First mark and execute sell tranches at today's close.
        for lot in lots:
            if lot.sold1 and lot.sold2:
                continue
            series = paths.get(lot.code)
            price = float(series[session_idx]) if series is not None else float("nan")
            if not math.isfinite(price) or price <= 0:
                continue
            if not lot.sold1 and price >= lot.line1:
                cash += lot.units * 0.5 * price * (1 - SELL_COST)
                lot.sold1 = True
            if not lot.sold2 and price >= lot.line2:
                cash += lot.units * 0.5 * price * (1 - SELL_COST)
                lot.sold2 = True

        # Account value before today's new contribution or buys; this drives TWR.
        holdings_value = 0.0
        active_codes = set()
        for lot in lots:
            series = paths.get(lot.code)
            if series is None or not math.isfinite(float(series[session_idx])):
                continue
            unsold_fraction = (0.5 if not lot.sold1 else 0.0) + (0.5 if not lot.sold2 else 0.0)
            if unsold_fraction:
                active_codes.add(lot.code)
                holdings_value += lot.units * unsold_fraction * float(series[session_idx])
        before_flow = cash + holdings_value

        flow = 1.0 if installment and session in session_refs else 0.0
        if flow:
            cash += flow
        if session in session_refs:
            for day in session_refs[session]:
                candidates = by_day.get(day)
                if candidates is None or candidates.empty or cash <= 0:
                    continue
                eligible = []
                for _, row in candidates.iterrows():
                    code = str(row["종목코드"]).zfill(6)
                    if code not in paths or any(pd.Timestamp(b) > pd.Timestamp(day)
                                                for b in price_cache[code][1]):
                        continue
                    price = float(paths[code][session_idx])
                    if not math.isfinite(price) or price <= 0 or pd.isna(row["기준가_원"]):
                        continue
                    eligible.append((row, code, price))
                if not eligible:
                    continue
                # Spread all available proceeds/contributions equally across today's top N.
                amount_each = cash / len(eligible)
                cash = 0.0
                for row, code, price in eligible:
                    base = float(row["기준가_원"])
                    lot_units = amount_each * (1 - BUY_COST) / price
                    lots.append(Lot(code, lot_units, float(row["매도1"]),
                                    float(row["매도2"])))
                    buy_count += 1

        total = cash
        active_codes = set()
        for lot in lots:
            series = paths.get(lot.code)
            if series is None or not math.isfinite(float(series[session_idx])):
                continue
            remaining = (0.5 if not lot.sold1 else 0.0) + (0.5 if not lot.sold2 else 0.0)
            if remaining:
                active_codes.add(lot.code)
                total += lot.units * remaining * float(series[session_idx])
        # TWR excludes fresh contributions: derive today's return before buys/flow
        # from the marked pre-flow account value, then chain the unit NAV.
        if previous_total is not None and previous_total > 0:
            daily_return = before_flow / previous_total - 1
            nav_unit *= max(0.0, 1 + daily_return)
        elif installment and flow:
            nav_unit = total / flow
        previous_total = total
        if session == calendar[0]:
            nav_points.append((session - pd.Timedelta(nanoseconds=1), 1.0))
        nav_points.append((session, nav_unit if installment else total))
        gross_values.append((session, total))
        cash_values.append((session, cash))
        holdings_counts.append((session, len(active_codes)))

    nav = pd.Series(dict(nav_points))
    values = pd.Series(dict(gross_values))
    cash_series = pd.Series(dict(cash_values))
    count_series = pd.Series(dict(holdings_counts))
    elapsed = max(1, (calendar[-1] - pd.Timestamp(start)).days)
    if installment:
        cagr = _cagr(1.0, float(nav.iloc[-1]), elapsed)
        average_cash = float((cash_series / values.replace(0, pd.NA)).fillna(0).mean() * 100)
    else:
        cagr = _cagr(1.0, float(values.iloc[-1]), elapsed)
        average_cash = float((cash_series / values.replace(0, pd.NA)).fillna(0).mean() * 100)
    return {
        "CAGR%": cagr,
        "MDD%": _drawdown(nav),
        "평균 보유 종목 수": float(count_series.mean()),
        "현금 비중 평균%": average_cash,
        "최종 평가액": float(values.iloc[-1]),
        "최종 TWR 배수": float(nav.iloc[-1]),
        "매수 건수": buy_count,
        "최종 보유 코드": sorted({lot.code for lot in lots if not (lot.sold1 and lot.sold2)}),
        "nav": nav,
    }


def portfolio_reinvest(days: list[str], picks: pd.DataFrame, indexes: dict[str, pd.Series],
                       price_cache: dict, start: str, n: int,
                       installment: bool = False) -> dict:
    """Run v9 50/50 sale-line reinvestment; adds the specified amount monthly if installment."""
    frame = picks.copy()
    frame["종목코드"] = frame["종목코드"].astype(str).str.zfill(6)
    frame = frame.rename(columns={"기준가(원)": "기준가_원"})
    return _simulate(days, frame, indexes, price_cache, start, n, installment)


def index_hold(days: list[str], indexes: dict[str, pd.Series], start: str,
               installment: bool = False) -> dict:
    """Same-day KOSPI buy-and-hold benchmark with optional equal monthly deposits."""
    calendar = indexes["코스피"].loc[pd.Timestamp(start):pd.Timestamp("2026-09-30")].index
    series = indexes["코스피"].reindex(calendar, method="ffill")
    if not len(series):
        return {}
    refs = {d: calendar[calendar >= pd.Timestamp(d)][0] for d in days
            if start <= d <= str(calendar[-1].date()) and len(calendar[calendar >= pd.Timestamp(d)])}
    session_refs = set(refs.values())
    shares, cash, nav_unit = 0.0, 0.0 if installment else 1.0 / float(series.iloc[0]), 1.0
    if not installment:
        shares = 1.0 / float(series.iloc[0])
    values, nav_points = [], []
    previous_total = None
    for day, price in series.items():
        flow = 1.0 if installment and day in session_refs else 0.0
        before = shares * float(price) + cash
        if flow:
            cash += flow
        if installment and day in session_refs:
            shares += cash / float(price)
            cash = 0
        total = shares * float(price) + cash
        if previous_total is not None and previous_total > 0:
            nav_unit *= max(0.0, before / previous_total)
        elif installment and flow:
            nav_unit = total / flow
        previous_total = total
        values.append((day, total))
        if day == calendar[0]:
            nav_points.append((day - pd.Timedelta(nanoseconds=1), 1.0))
        nav_points.append((day, nav_unit if installment else total))
    nav, values = pd.Series(dict(nav_points)), pd.Series(dict(values))
    elapsed = max(1, (calendar[-1] - pd.Timestamp(start)).days)
    return {"CAGR%": _cagr(1, float(nav.iloc[-1]), elapsed), "MDD%": _drawdown(nav),
            "최종 평가액": float(values.iloc[-1]), "nav": nav}
