"""Keep every run's picks and measure how they have done since.

There is no historical investor-flow data to backtest with, so the tool builds its own record:
each run appends the stocks it selected, and later runs price those records against the market.
A supply-only group is recorded beside the gated picks so the value gate can be judged on results.
"""

from __future__ import annotations

from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

import pandas as pd

from .price import BASE_URL, MAX_WORKERS, _get_json, _subtract_months, break_days

HISTORY_COLUMNS = [
    "기준일", "기록시각", "그룹", "순위", "종목코드", "종목명", "기준가(원)",
    "수급가격점수", "가치점수", "최종점수", "상승여력(%)", "목표주가(원)",
]
GROUP_PICKS = "본질 통과"
GROUP_ROE = "수급+ROE 추천"
GROUP_DX = "D-X 참고"
GROUP_MAIN = "장기보유+저평가 추천"
GROUP_CUSTOM = "사용자 조건 추천"
GROUP_FIXED = "고정+촉매 추천"
GROUP_FIXED_V2 = "비교군: 고정+촉매 v2"  # the five-year rule frozen earlier on 2026-09-26
GROUP_FIXED_ALL = "비교군: 고정 통과 전체"
GROUP_V4 = "v4 가치 추천"  # 2026-09-27~10-03: 촉매 없는 가치 규칙(1차 매도가에 전부 매도). 옛 기록 보관용
GROUP_V5 = "v5 가치 추천"  # 2026-10-03: v4와 같은 추천, 파는 선만 반반(1차 매도가 절반 + 2차 매도가 절반). 옛 기록 보관용
GROUP_V6 = "v6 가치 추천"  # 2026-10-03: v5 + 사업 성격 태그(제외·감점) — 6년 반 비교에서 v5보다 나빠 불채택, 짧게만 기록됨(보관용)
GROUP_V7 = "v7 가치 추천"  # 2026-10-03: v5 + 해외 법인·중국 기업 + 3년 전보다 낮으면 제외. 옛 기록 보관용
GROUP_V9 = "v9 가치 추천"  # 2026-10-03~: v7에서 이익 추세 제외를 '계속 줄어드는 회사만'으로(회복 중이면 통과). 기록의 목표주가 = 1차 매도가
FIXED_PICKS = 10
GROUP_DROPPED = "비교군: 본질 탈락"
GROUP_SUPPLY_ONLY = "비교군: 수급만 상위 10"
SUPPLY_ONLY_COUNT = 10
INDEX_BY_MARKET = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}
# Fixed holding periods, so a 기준일 from last year and one from last week are judged alike.
HORIZONS = (1, 3, 6, 12)  # value signals may need longer than the 3-month supply window (external review)


def _day(value: object) -> date | None:
    return _text_day(str(value or ""))


@lru_cache(maxsize=None)
def _text_day(value: str) -> date | None:
    text = value.strip().replace("-", "")[:8]
    try:
        return datetime.strptime(text, "%Y%m%d").date()
    except ValueError:
        return None


def _closes(code: str) -> tuple[list[tuple[date, float]], list[date]]:
    """Daily closes (oldest first) and split/merger dates for one stock; empty when unavailable."""
    try:
        history = _get_json(f"{BASE_URL}/s/{code}_history.json")
        columns = history.get("columns", [])
        day_at, close_at = columns.index("date"), columns.index("close")
    except Exception:
        return [], []
    closes = sorted(
        (when, float(row[close_at]))
        for row in history.get("rows", [])
        if (when := _day(row[day_at])) and row[close_at] not in (None, "")
    )
    return closes, break_days(history)


def _peak(closes: list[tuple[date, float]], breaks: list[date], start: date | None, base: float):
    """Best close after 기준일 as a return on the 기준가, and its date.

    Closes only (no intraday highs in the data). A split or merger after 기준일 changes the price
    scale, so no peak is reported then.
    """
    if not start or not base or any(when > start for when in breaks):
        return None, ""
    later = [(close, when) for when, close in closes if when > start]
    if not later:
        return None, ""
    close, when = max(later)
    return (close / base - 1) * 100, f"{when:%Y-%m-%d}"


def _last_close(closes: list[tuple[date, float]], day: date) -> float | None:
    found = [close for when, close in closes if when <= day]
    return found[-1] if found else None


def _at_horizon(
    closes: list[tuple[date, float]],
    breaks: list[date],
    start: date | None,
    base: float,
    months: int,
    last_day: date | None,
) -> tuple[float | None, float | None]:
    """Return after a fixed number of months, and the best close within that window.

    Blank until the window has fully passed, and when a split or merger falls inside it.
    """
    if not start or not base or not last_day:
        return None, None
    end = _subtract_months(start, -months)
    if end > last_day or any(start < when <= end for when in breaks):
        return None, None
    close = _last_close(closes, end)
    window = [close for when, close in closes if start < when <= end]
    return (
        (close / base - 1) * 100 if close else None,
        (max(window) / base - 1) * 100 if window else None,
    )


def _target_hit(
    closes: list[tuple[date, float]], breaks: list[date], start: date | None, base: float, target: float,
) -> tuple[str, float | None, float | None, float | None]:
    """Whether the target was reached after 기준일: the day, the close sold at, and the worst close
    (as a return) before then — or up to now while still held. Closes only; blank after a split."""
    if not start or not base or not target or target != target or any(when > start for when in breaks):
        return "", None, None, None
    worst = 0.0
    for when, close in closes:
        if when <= start:
            continue
        worst = min(worst, (close / base - 1) * 100)
        if close >= target:
            return f"{when:%Y-%m-%d}", (when - start).days, close, worst
    return "", None, None, worst


def record_picks(
    history_path: Path,
    picks: pd.DataFrame,
    dropped: pd.DataFrame,
    supply_ranked: pd.DataFrame,
    as_of: str,
    period: str,
    roe_picks: pd.DataFrame | None = None,
    dx_picks: pd.DataFrame | None = None,
    main_picks: pd.DataFrame | None = None,
    only_main: str | None = None,
    fixed_all: pd.DataFrame | None = None,
    fixed_v2: pd.DataFrame | None = None,
    fixed_v4: pd.DataFrame | None = None,
) -> None:
    """Append this run's picks (the 수급+ROE list and the gated list) and two comparison groups.

    The dropped candidates share the picks' supply universe, so picks vs dropped isolates what the
    value gate adds; the supply-only top 10 shows what ranking by supply alone would have chosen.
    Groups carry the supply period, so runs of different month counts on the same day are kept apart; rerunning
    the same period on the same 기준일 replaces that run's rows.
    """
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def rows(frame: pd.DataFrame, group: str, rank_column: str) -> pd.DataFrame:
        def numbers(column: str):
            # The comparison group has no 최종점수; keep a float column so concat stays well-typed.
            return frame[column].astype(float).to_numpy() if column in frame else float("nan")

        out = pd.DataFrame({
            "기준일": as_of,
            "기록시각": stamp,
            "그룹": group,
            "순위": frame[rank_column].to_numpy(),
            "종목코드": frame["종목코드"].astype(str).str.zfill(6).to_numpy(),
            "종목명": frame["종목명"].to_numpy(),
            "기준가(원)": numbers("현재종가(원)"),
            "수급가격점수": numbers("수급가격점수"),
            "가치점수": numbers("가치점수"),
            "최종점수": numbers("최종점수"),
            "상승여력(%)": numbers("상승여력(%)"),
            # The price to sell at (user rule 2026-09-26: hold until the target, then sell), fixed
            # on the day of the pick: the fair value both appraisers agree on.
            "목표주가(원)": (
                numbers("목표주가(원)") if "목표주가(원)" in frame
                else numbers("현재종가(원)") * (1 + numbers("저평가 여유(%)") / 100) if "저평가 여유(%)" in frame
                else float("nan")
            ),
        }, index=range(len(frame)))
        return out[HISTORY_COLUMNS]

    period = f" ({period})"
    if only_main:
        # A run under user-chosen rules records only its picks, under its own group name.
        group = only_main + period
        new = rows(main_picks, group, "추천순위") if main_picks is not None and len(main_picks) else pd.DataFrame(columns=HISTORY_COLUMNS)
        history_path.parent.mkdir(parents=True, exist_ok=True)
        if history_path.exists():
            old_rows = pd.read_csv(history_path, dtype={"종목코드": str, "기준일": str}, encoding="utf-8-sig")
            old_rows = old_rows.loc[~((old_rows["기준일"] == as_of) & (old_rows["그룹"] == group))]
            new = pd.concat([old_rows, new], ignore_index=True)
        new.to_csv(history_path, index=False, encoding="utf-8-sig")
        return
    new = pd.concat([
        *([rows(roe_picks, GROUP_ROE + period, "추천순위")] if roe_picks is not None else []),
        *([rows(dx_picks, GROUP_DX + period, "추천순위")] if dx_picks is not None and len(dx_picks) else []),
        *([rows(main_picks, GROUP_MAIN + period, "추천순위")] if main_picks is not None and len(main_picks) else []),
        *([rows(fixed_all.head(FIXED_PICKS), GROUP_FIXED + period, "순위"),
           rows(fixed_all.assign(최종점수=fixed_all["촉매 점수"]), GROUP_FIXED_ALL + period, "순위")]
          if fixed_all is not None and len(fixed_all) else []),
        *([rows(fixed_v2.head(FIXED_PICKS), GROUP_FIXED_V2 + period, "순위")] if fixed_v2 is not None and len(fixed_v2) else []),
        *([rows(fixed_v4.head(FIXED_PICKS), GROUP_V9 + period, "순위")] if fixed_v4 is not None and len(fixed_v4) else []),
        rows(picks, GROUP_PICKS + period, "최종순위"),
        rows(dropped, GROUP_DROPPED + period, "수급순위"),
        rows(supply_ranked.head(SUPPLY_ONLY_COUNT), GROUP_SUPPLY_ONLY + period, "수급순위"),
    ], ignore_index=True)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    if history_path.exists():
        old = pd.read_csv(history_path, dtype={"종목코드": str, "기준일": str}, encoding="utf-8-sig")
        # A list that came out empty this time still replaces that day's earlier rows, so a stock
        # no longer picked under the current rule does not linger in the record.
        replaced = set(new["그룹"])
        replaced |= {GROUP_MAIN + period} if main_picks is not None else set()
        replaced |= {GROUP_DX + period} if dx_picks is not None else set()
        replaced |= {GROUP_FIXED + period, GROUP_FIXED_ALL + period} if fixed_all is not None else set()
        replaced |= {GROUP_FIXED_V2 + period} if fixed_v2 is not None else set()
        replaced |= {GROUP_V9 + period} if fixed_v4 is not None else set()
        old = old.loc[~((old["기준일"] == as_of) & old["그룹"].isin(replaced))]
        new = pd.concat([old, new], ignore_index=True)
    new.to_csv(history_path, index=False, encoding="utf-8-sig")


def track_performance(history_path: Path) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """Price every recorded pick at the latest close and compare with its market index."""
    if not history_path.exists():
        return None
    history = pd.read_csv(history_path, dtype={"종목코드": str, "기준일": str}, encoding="utf-8-sig")
    if history.empty:
        return None

    quotes = _get_json(f"{BASE_URL}/quotes.json")
    items = quotes.get("rows") or quotes.get("data") or quotes.get("items") or []
    latest_day = str(quotes.get("as_of_iso") or quotes.get("as_of") or "")
    by_code = {
        str(item.get("종목코드") or item.get("code") or "").zfill(6): item for item in items
    }
    index_series = _get_json(f"{BASE_URL}/market_index_history.json").get("series", {})
    index_rows = {
        name: sorted((_day(day), float(close)) for day, close in series.get("rows", []) if _day(day))
        for name, series in index_series.items()
    }

    index_days = {name: [when for when, _ in rows] for name, rows in index_rows.items()}

    def index_close(name: str, day: date | None) -> float | None:
        """The last close on or before day — binary search (2026-09-27: the scan took 31 seconds)."""
        rows = index_rows.get(name) or []
        if not day or not rows:
            return None
        at = bisect_right(index_days[name], day)
        return rows[at - 1][1] if at else None

    today = _day(latest_day)
    current, markets = [], []
    for code in history["종목코드"]:
        item = by_code.get(str(code).zfill(6), {})
        price = item.get("clpr", item.get("close"))
        current.append(float(price) if price not in (None, "") else None)
        markets.append(item.get("mrktCtg", ""))
    history["현재가(원)"] = current
    history["현재가 기준일"] = latest_day
    history["시장"] = markets
    history["경과일"] = [
        (today - start).days if today and (start := _day(day)) else None for day in history["기준일"]
    ]
    history["수익률(%)"] = (history["현재가(원)"] / history["기준가(원)"] - 1) * 100
    market_returns = []
    for market, day in zip(history["시장"], history["기준일"]):
        name = INDEX_BY_MARKET.get(str(market))
        start, end = (index_close(name, _day(day)), index_close(name, today)) if name else (None, None)
        market_returns.append((end / start - 1) * 100 if start and end else None)
    history["시장지수 수익률(%)"] = market_returns
    history["초과수익률(%)"] = history["수익률(%)"] - history["시장지수 수익률(%)"]

    # Where a stock went at its best since 기준일, so a later slide does not hide that the pick worked.
    codes = sorted(set(history["종목코드"].astype(str).str.zfill(6)))
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        series = dict(zip(codes, executor.map(_closes, codes)))
    peaks = [
        _peak(*series[str(code).zfill(6)], _day(day), base)
        for code, day, base in zip(history["종목코드"], history["기준일"], history["기준가(원)"])
    ]
    history["최대 상승률(%)"] = [peak for peak, _ in peaks]
    history["최고 종가일"] = [when for _, when in peaks]

    # The user's rule (2026-09-26): hold until the target price, then sell — so a pick is scored by
    # whether and how fast it got there, and what it made (at the target, or now while still held).
    if "목표주가(원)" not in history:
        history["목표주가(원)"] = float("nan")
    # A stock already above its fair value on 기준일 has no target to reach (it was dear, not cheap).
    dear = history["목표주가(원)"] <= history["기준가(원)"]
    history.loc[dear, "목표주가(원)"] = float("nan")
    has_target = history["목표주가(원)"].notna()
    hits = [
        _target_hit(*series[str(code).zfill(6)], _day(day), base, target)
        for code, day, base, target in zip(
            history["종목코드"], history["기준일"], history["기준가(원)"], history["목표주가(원)"]
        )
    ]
    history["목표까지(%)"] = (history["목표주가(원)"] / history["기준가(원)"] - 1) * 100
    history["목표 도달일"] = [hit for hit, *_ in hits]
    history["도달까지 일수"] = [days for _, days, _, _ in hits]
    history["상태"] = [
        "" if not has and not is_dear else "이미 비쌈(목표 없음)" if not has else "도달(매도)" if hit else "판단 불가(가격 없음)" if not closes else "판단 불가(분할)" if worst is None else "보유 중"
        for has, is_dear, (hit, _, _, worst), (closes, _) in zip(
            has_target, dear, hits, (series[str(code).zfill(6)] for code in history["종목코드"])
        )
    ]
    history["결과 수익률(%)"] = [
        (sold / base - 1) * 100 if sold else now
        for (_, _, sold, _), base, now in zip(hits, history["기준가(원)"], history["수익률(%)"])
    ]
    history.loc[~has_target, "결과 수익률(%)"] = None
    history["도달 전 최저(%)"] = [
        None if has and not series[str(code).zfill(6)][0] else worst
        for code, has, (*_, worst) in zip(history["종목코드"], has_target, hits)
    ]

    for months in HORIZONS:
        fixed = [
            _at_horizon(*series[str(code).zfill(6)], _day(day), base, months, today)
            for code, day, base in zip(history["종목코드"], history["기준일"], history["기준가(원)"])
        ]
        index_fixed = []
        for market, day in zip(history["시장"], history["기준일"]):
            name, start = INDEX_BY_MARKET.get(str(market)), _day(day)
            end = _subtract_months(start, -months) if start else None
            first = index_close(name, start) if name else None
            last = index_close(name, end) if name and end and today and end <= today else None
            index_fixed.append((last / first - 1) * 100 if first and last else None)
        history[f"{months}개월 수익률(%)"] = [value for value, _ in fixed]
        history[f"{months}개월 초과수익률(%)"] = history[f"{months}개월 수익률(%)"] - pd.Series(
            index_fixed, index=history.index, dtype=float
        )
        history[f"{months}개월 내 최대 상승률(%)"] = [peak for _, peak in fixed]

    summary = (
        history.groupby(["기준일", "그룹"], sort=False)
        .agg(
            종목수=("종목코드", "count"),
            경과일=("경과일", "first"),
            평균수익률=("수익률(%)", "mean"),
            평균초과수익률=("초과수익률(%)", "mean"),
            상승종목비율=("수익률(%)", lambda values: (values > 0).mean() * 100),
            평균최대상승률=("최대 상승률(%)", "mean"),
            중앙최대상승률=("최대 상승률(%)", "median"),
            목표있음=("목표주가(원)", "count"),
            목표까지=("목표까지(%)", "mean"),
            도달=("상태", lambda values: (values == "도달(매도)").sum()),
            도달일수=("도달까지 일수", "median"),
            결과수익률=("결과 수익률(%)", "mean"),
            도달전최저=("도달 전 최저(%)", "median"),
            **{
                f"{months}개월 {label}": (f"{months}개월 {column}", how)
                for months in HORIZONS
                for label, column, how in (
                    ("평균 수익률(%)", "수익률(%)", "mean"),
                    ("수익률 중앙값(%)", "수익률(%)", "median"),
                    ("평균 초과수익률(%)", "초과수익률(%)", "mean"),
                    ("최대 상승률 중앙값(%)", "내 최대 상승률(%)", "median"),
                )
            },
        )
        .reset_index()
        .rename(columns={
            "평균수익률": "평균 수익률(%)",
            "평균초과수익률": "평균 초과수익률(%)",
            "상승종목비율": "오른 종목 비율(%)",
            "평균최대상승률": "평균 최대 상승률(%)",
            "중앙최대상승률": "최대 상승률 중앙값(%)",
            "목표있음": "목표 있는 종목수",
            "목표까지": "기준일 목표까지 평균(%)",
            "도달": "목표 도달(매도) 종목수",
            "도달일수": "도달까지 일수 중앙값",
            "결과수익률": "결과 수익률 평균(%)",
            "도달전최저": "도달 전 최저 중앙값(%)",
        })
        .sort_values(["기준일", "그룹"], ascending=[False, True])
    )
    summary.insert(
        summary.columns.get_loc("목표 도달(매도) 종목수") + 1, "목표 도달률(%)",
        summary["목표 도달(매도) 종목수"] / summary["목표 있는 종목수"].where(lambda n: n > 0) * 100,
    )
    # Target-based columns first: that is how the rule is judged; fixed-period returns stay as extra.
    first = ["기준일", "그룹", "종목수", "경과일", "목표 있는 종목수", "기준일 목표까지 평균(%)", "목표 도달(매도) 종목수",
             "목표 도달률(%)", "도달까지 일수 중앙값", "결과 수익률 평균(%)", "도달 전 최저 중앙값(%)"]
    summary = summary[first + [c for c in summary.columns if c not in first]]
    lead = ["기준일", "그룹", "순위", "종목코드", "종목명", "기준가(원)", "목표주가(원)", "목표까지(%)", "상태",
            "목표 도달일", "도달까지 일수", "결과 수익률(%)", "도달 전 최저(%)"]
    history = history[lead + [c for c in history.columns if c not in lead]]
    detail = history.sort_values(["기준일", "그룹", "순위"], ascending=[False, True, True])
    return summary, detail
