"""Fixed one-year rotation simulation for the preregistered 029 study."""
from __future__ import annotations

import math

import pandas as pd

from smartmoney.portfolio_reinvest import BUY_COST, SELL_COST, _cagr, _drawdown, _series


def portfolio_rotation(days: list[str], picks: pd.DataFrame, indexes: dict[str, pd.Series],
                       price_cache: dict, start: str, n: int,
                       installment: bool = False, fill_previous: bool = True) -> dict:
    """Simulate monthly purchases with a fixed 365-calendar-day holding period.

    Lump sum uses a twelve-base-date deployment ladder. Installments contribute
    one unit on each base date and report time-weighted returns, matching A.
    """
    if n <= 0:
        raise ValueError("n은 양수여야 합니다.")
    calendar = indexes["코스피"].loc[pd.Timestamp(start):]
    calendar = calendar.loc[calendar.index <= pd.Timestamp("2026-09-30")].index
    if not len(calendar):
        return {}

    frame = picks.copy()
    frame["종목코드"] = frame["종목코드"].astype(str).str.zfill(6)
    if "기준가_원" not in frame and "기준가(원)" in frame:
        frame = frame.rename(columns={"기준가(원)": "기준가_원"})
    by_day = {
        str(day): (group.sort_values("순위", kind="stable") if "순위" in group else group).head(10)
        for day, group in frame.groupby("기준일", sort=False)
    }

    paths = {code: _series(data[0]).loc[:calendar[-1]].reindex(calendar, method="ffill").to_numpy(dtype=float)
             for code, data in price_cache.items()}
    reference_days = [str(d) for d in days if start <= str(d) <= str(calendar[-1].date())]
    refs = {d: calendar[calendar >= pd.Timestamp(d)][0] for d in reference_days
            if len(calendar[calendar >= pd.Timestamp(d)])}
    session_refs: dict[pd.Timestamp, list[str]] = {}
    for day, session in refs.items():
        session_refs.setdefault(session, []).append(day)
    day_position = {day: i for i, day in enumerate(days)}
    ladder_position = {day: i for i, day in enumerate(reference_days)}

    cash = 0.0
    reserve = 0.0 if installment else 1.0
    lots: list[dict] = []
    events: list[dict] = []
    fill_buys: list[dict] = []
    buy_count = held_skips = previous_fills = 0
    nav_unit = 1.0
    previous_total = None
    nav_points, gross_values, cash_values, holdings_counts = [], [], [], []

    for session_idx, session in enumerate(calendar):
        # Sell lots due today, or at the first valid close after the due date.
        for lot in lots:
            if lot["sold"] or session < lot["due_session"]:
                continue
            series = paths.get(lot["code"])
            price = float(series[session_idx]) if series is not None else float("nan")
            if not math.isfinite(price) or price <= 0:
                continue
            gross = lot["units"] * price
            net = gross * (1 - SELL_COST)
            ret = (price / lot["entry"] - 1) * 100
            event = {"종류": "1년매도", "매수일": lot["buy_session"].date().isoformat(),
                     "매도일": session.date().isoformat(), "종목코드": lot["code"],
                     "보유일수": (session - lot["buy_session"]).days, "진입가": lot["entry"],
                     "매도가": price, "수익률%": ret, "매도금액": gross,
                     "매도금액(비용후)": net}
            events.append(event)
            cash += net
            lot["sold"] = True
            lot["sale_return"] = ret
            lot["sale_day"] = session.date().isoformat()

        # Mark account before new cash flows and purchases, as in _simulate.
        holdings_value = 0.0
        active_codes = set()
        for lot in lots:
            if lot["sold"]:
                continue
            series = paths.get(lot["code"])
            price = float(series[session_idx]) if series is not None else float("nan")
            if math.isfinite(price):
                holdings_value += lot["units"] * price
                active_codes.add(lot["code"])
        before_flow = reserve + cash + holdings_value

        flow = 1.0 if installment and session in session_refs else 0.0
        if flow:
            cash += flow

        for day in session_refs.get(session, []):
            if not installment:
                ladder_idx = ladder_position.get(day, 12)
                if ladder_idx < 12:
                    transfer = min(reserve, 1.0 / 12.0)
                    reserve -= transfer
                    cash += transfer
                elif reserve > 0:
                    cash += reserve
                    reserve = 0.0
            if cash <= 0:
                continue
            selected: list[tuple[pd.Series, str, float, bool]] = []
            used: set[str] = set()
            held_codes = {lot["code"] for lot in lots if not lot["sold"]}

            def consider(source_day: str, is_previous: bool) -> None:
                nonlocal held_skips
                candidates = by_day.get(source_day)
                if candidates is None:
                    return
                for _, row in candidates.iterrows():
                    code = str(row["종목코드"]).zfill(6)
                    if code in held_codes:
                        held_skips += 1
                        continue
                    if code in used:
                        continue
                    if code not in paths or any(pd.Timestamp(b) > pd.Timestamp(day)
                                                for b in price_cache[code][1]):
                        continue
                    price = float(paths[code][session_idx])
                    base_value = row.get("기준가_원", row.get("기준가(원)", float("nan")))
                    if not math.isfinite(price) or price <= 0 or pd.isna(base_value):
                        continue
                    selected.append((row, code, price, is_previous))
                    used.add(code)
                    if len(selected) >= n:
                        return
                    # A caller may ask for previous-list candidates only after
                    # all current-date candidates have been considered.
                    if len(selected) >= n:
                        return

            consider(day, False)
            if fill_previous and len(selected) < n:
                i = day_position.get(day)
                if i is not None and i > 0:
                    consider(str(days[i - 1]), True)

            if not selected:
                continue
            allocation = cash / len(selected)
            cash = 0.0
            for row, code, price, from_previous in selected:
                units = allocation * (1 - BUY_COST) / price
                lot = {"code": code, "units": units, "entry": price, "sold": False,
                       "buy_session": session, "buy_day": day,
                       "buy_amount": allocation,
                       "due_session": session + pd.Timedelta(days=365),
                       "fill_record": None}
                lots.append(lot)
                buy_count += 1
                if from_previous:
                    previous_fills += 1
                    record = {"기준일": day, "종목코드": code,
                              "1년수익률%": None, "매수일": session.date().isoformat()}
                    fill_buys.append(record)
                    lot["fill_record"] = record

        total = reserve + cash
        active_codes = set()
        for lot in lots:
            if lot["sold"]:
                continue
            series = paths.get(lot["code"])
            price = float(series[session_idx]) if series is not None else float("nan")
            if math.isfinite(price):
                total += lot["units"] * price
                active_codes.add(lot["code"])
        if previous_total is not None and previous_total > 0:
            nav_unit *= max(0.0, 1 + (before_flow / previous_total - 1))
        elif installment and flow:
            nav_unit = total / flow
        previous_total = total
        if session == calendar[0]:
            nav_points.append((session - pd.Timedelta(nanoseconds=1), 1.0))
        nav_points.append((session, nav_unit if installment else total))
        gross_values.append((session, total))
        cash_values.append((session, cash + reserve))
        holdings_counts.append((session, len(active_codes)))

    for lot in lots:
        if lot["fill_record"] is not None and lot["sold"]:
            lot["fill_record"]["1년수익률%"] = lot.get("sale_return")
    buys = [{"기준일": lot["buy_day"], "매수일": lot["buy_session"].date().isoformat(),
             "종목코드": lot["code"], "진입가": lot["entry"],
             "매수금액": lot["buy_amount"], "매수금액(비용후)": lot["buy_amount"] * (1 - BUY_COST),
             "매도일": lot.get("sale_day"),
             "1년수익률%": lot.get("sale_return")}
            for lot in lots]
    nav = pd.Series(dict(nav_points))
    values = pd.Series(dict(gross_values))
    cash_series = pd.Series(dict(cash_values))
    count_series = pd.Series(dict(holdings_counts))
    elapsed = max(1, (calendar[-1] - pd.Timestamp(start)).days)
    average_cash = float((cash_series / values.replace(0, pd.NA)).fillna(0).mean() * 100)
    cagr = _cagr(1.0, float(nav.iloc[-1] if installment else values.iloc[-1]), elapsed)
    return {
        "CAGR%": cagr, "MDD%": _drawdown(nav),
        "평균 보유 종목 수": float(count_series.mean()), "현금 비중 평균%": average_cash,
        "최종 평가액": float(values.iloc[-1]), "최종 TWR 배수": float(nav.iloc[-1]),
        "매수 건수": buy_count, "경과일": elapsed, "nav": nav,
        "보유중_건너뜀_횟수": held_skips, "이전목록_채움_횟수": previous_fills,
        "이전목록_채움_매수": fill_buys,
        "매수 기록": buys,
        "1년매도_수익률목록": [float(e["수익률%"] ) for e in events],
        "매도 기록": events,
    }
