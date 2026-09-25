"""Compare candidate ranking rules on every past run, without rerunning the program.

Each result workbook keeps the full supply ranking (수급 전체 분석) and every candidate's
financials (가치평가 전체), so any rule can be replayed on any 기준일 and judged by what its
picks did over a fixed 1 and 3 months afterwards. Run with:

    .venv\\Scripts\\python -m smartmoney.analysis.rule_compare   (PYTHONPATH=src)

It writes output/후보공식_비교_실행{시각}.xlsx and changes nothing else.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from .price import BASE_URL, MAX_WORKERS, _get_json, _subtract_months
from .tracking import HORIZONS, INDEX_BY_MARKET, _at_horizon, _closes, _day, _last_close

PICK_COUNT = 10  # picks per supply-ranked rule, matching the 수급만 상위 10 comparison group
ROE_POOL = 30  # rule D takes the best ROE among this many top supply stocks
MIN_MARKET_CAP = 1_000 * 1e8
OUTPUT = Path("output")

RULES = {
    "A 수급만 상위 10": "시총 1,000억 이상 수급 후보를 수급가격점수 순으로 10개 (재무 무관)",
    "B 수급 + 위험 제외": "A에서 최근 12개월 적자·자본잠식·5년 평균 오너어닝 마이너스·재무 자료 없음을 빼고 10개",
    "C 수급 + 최근 흑자만": "A에서 최근 12개월 적자·자본잠식·재무 자료 없음만 빼고 10개 (과거 적자 이력 허용 = 흑자 전환 허용)",
    "D 수급 상위 30 중 ROE 상위 10": "수급 상위 30개 중 ROE(TTM)가 높은 10개",
    "E 지금 방식 (본질 통과)": "버핏 게이트 + 상승여력 > 0 통과 종목 전부 (그날 실행 결과 그대로)",
    "F 코스닥 20일선 전환": "기준일 코스닥이 20일 이동평균 위면 A, 아래면 E",
    "G 코스피 20일선 전환": "기준일 코스피가 20일 이동평균 위면 A, 아래면 E",
    "H 코스닥 60일선 전환": "기준일 코스닥이 60일 이동평균 위면 A, 아래면 E",
    "I 시장별 균형 5+5": "코스피·코스닥 각각 수급가격점수 상위 5개씩 (한쪽 시장 쏠림 방지)",
    "J 시장별 균형 + 위험 제외 5+5": "B의 위험 제외 조건을 적용한 뒤 코스피·코스닥 각각 상위 5개씩",
    "전체 후보 (기준선)": "시총 1,000억 이상 수급 후보 전부",
}
PER_MARKET = 5  # picks per market for the balanced rules


def _runs() -> dict[date, Path]:
    """Latest result workbook for each 기준일, read from the file name (시작일~기준일_실행시각)."""
    runs: dict[date, tuple[str, Path]] = {}
    for path in OUTPUT.glob("스마트머니_분석_*~*_실행*.xlsx"):
        match = re.search(r"~(\d{8})_실행(\d{8}_\d{6})", path.name)
        if not match:
            continue
        day = datetime.strptime(match[1], "%Y%m%d").date()
        if day not in runs or match[2] > runs[day][0]:
            runs[day] = (match[2], path)
    return {day: path for day, (_, path) in sorted(runs.items())}


def _read_run(path: Path) -> tuple[pd.DataFrame, set[str]]:
    """Eligible supply candidates in supply order, joined with financials, and the E picks."""
    supply = pd.read_excel(path, "수급 전체 분석", dtype={"종목코드": str})
    supply["종목코드"] = supply["종목코드"].str.zfill(6)
    supply = supply.loc[supply["시가총액(원)"] >= MIN_MARKET_CAP].sort_values("수급가격점수", ascending=False)
    value = pd.read_excel(path, "가치평가 전체", header=1, dtype={"종목코드": str})
    value["종목코드"] = value["종목코드"].str.zfill(6)
    keep = ["종목코드", "순이익(TTM, 억원)", "주의 신호", "오너어닝(5년 평균, 억원)", "ROE(%)", "재무제표 기준"]
    frame = supply.merge(value[keep], on="종목코드", how="left")
    picks = pd.read_excel(path, "본질 통과", header=1, dtype={"종목코드": str})
    picks = picks.loc[pd.to_numeric(picks["최종순위"], errors="coerce").notna()]
    return frame.reset_index(drop=True), set(picks["종목코드"].str.zfill(6))


def _above_average(rows: list[tuple[date, float]], day: date, length: int) -> bool | None:
    past = [close for when, close in rows if when <= day]
    if len(past) < length:
        return None
    return past[-1] > sum(past[-length:]) / length


def _picks(
    frame: pd.DataFrame, gated: set[str], regime: dict[str, bool | None], market_of: dict[str, str]
) -> dict[str, list[str]]:
    has_statements = frame["재무제표 기준"].fillna("") != ""
    losing = frame["순이익(TTM, 억원)"].fillna(0) <= 0
    impaired = frame["주의 신호"].fillna("").str.contains("자본잠식")
    negative_owner = frame["오너어닝(5년 평균, 억원)"].fillna(0) <= 0
    top = lambda mask: frame.loc[mask, "종목코드"].head(PICK_COUNT).tolist()  # noqa: E731
    everyone = pd.Series(True, index=frame.index)
    a = top(everyone)
    e = [code for code in frame["종목코드"] if code in gated]
    pool = frame.head(ROE_POOL).dropna(subset=["ROE(%)"])
    switch = lambda above: a if above else e  # noqa: E731
    market = frame["종목코드"].map(market_of)
    safe = has_statements & ~losing & ~impaired & ~negative_owner
    balanced = lambda mask: [  # noqa: E731
        code for name in ("KOSPI", "KOSDAQ") for code in frame.loc[mask & (market == name), "종목코드"].head(PER_MARKET)
    ]
    return {
        "A 수급만 상위 10": a,
        "B 수급 + 위험 제외": top(has_statements & ~losing & ~impaired & ~negative_owner),
        "C 수급 + 최근 흑자만": top(has_statements & ~losing & ~impaired),
        "D 수급 상위 30 중 ROE 상위 10": pool.nlargest(PICK_COUNT, "ROE(%)")["종목코드"].tolist(),
        "E 지금 방식 (본질 통과)": e,
        "F 코스닥 20일선 전환": switch(regime["코스닥20"]),
        "G 코스피 20일선 전환": switch(regime["코스피20"]),
        "H 코스닥 60일선 전환": switch(regime["코스닥60"]),
        "I 시장별 균형 5+5": balanced(everyone),
        "J 시장별 균형 + 위험 제외 5+5": balanced(safe),
        "전체 후보 (기준선)": frame["종목코드"].tolist(),
    }


def compare() -> Path:
    runs = _runs()
    if not runs:
        raise SystemExit("output 폴더에 '시작일~기준일_실행' 형식의 결과 파일이 없습니다.")
    quotes = _get_json(f"{BASE_URL}/quotes.json")
    items = quotes.get("rows") or quotes.get("data") or quotes.get("items") or []
    market_of = {str(item.get("종목코드") or item.get("code") or "").zfill(6): item.get("mrktCtg", "") for item in items}
    last_day = _day(quotes.get("as_of_iso") or quotes.get("as_of"))
    index_series = _get_json(f"{BASE_URL}/market_index_history.json").get("series", {})
    index_rows = {
        name: sorted((when, float(close)) for day, close in series.get("rows", []) if (when := _day(day)))
        for name, series in index_series.items()
    }

    loaded = {day: _read_run(path) for day, path in runs.items()}
    codes = sorted({code for frame, _ in loaded.values() for code in frame["종목코드"]})
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        series = dict(zip(codes, executor.map(_closes, codes)))

    detail_rows, regime_rows = [], []
    for day, (frame, gated) in loaded.items():
        regime = {
            f"{name}{length}": _above_average(index_rows.get(name, []), day, length)
            for name in ("코스피", "코스닥") for length in (20, 60)
        }
        regime_rows.append({"기준일": day, **{f"{key[:3]} {key[3:]}일선 위": value for key, value in regime.items()}})
        names = dict(zip(frame["종목코드"], frame["종목명"]))
        for rule, picked in _picks(frame, gated, regime, market_of).items():
            for code in picked:
                closes, breaks = series.get(code, ([], []))
                base = _last_close(closes, day)
                row = {
                    "기준일": day, "공식": rule, "종목코드": code, "종목명": names.get(code, ""),
                    "시장": market_of.get(code, ""),
                }
                for months in HORIZONS:
                    value, peak = _at_horizon(closes, breaks, day, base, months, last_day)
                    index = index_rows.get(INDEX_BY_MARKET.get(str(market_of.get(code, ""))), [])
                    end = _subtract_months(day, -months)
                    first = _last_close(index, day)
                    last = _last_close(index, end) if last_day and end <= last_day else None
                    row[f"{months}개월 수익률(%)"] = value
                    row[f"{months}개월 초과수익률(%)"] = (
                        value - (last / first - 1) * 100 if value is not None and first and last else None
                    )
                    row[f"{months}개월 내 최대 상승률(%)"] = peak
                detail_rows.append(row)

    detail = pd.DataFrame(detail_rows)
    by_day = (
        detail.groupby(["공식", "기준일"], sort=False)
        .agg(
            종목수=("종목코드", "count"),
            **{f"{m}개월 평균(%)": (f"{m}개월 수익률(%)", "mean") for m in HORIZONS},
            **{f"{m}개월 중앙값(%)": (f"{m}개월 수익률(%)", "median") for m in HORIZONS},
            **{f"{m}개월 초과(%)": (f"{m}개월 초과수익률(%)", "mean") for m in HORIZONS},
            코스피비중=("시장", lambda values: (values == "KOSPI").mean() * 100),
        )
        .reset_index()
    )
    baseline = by_day.loc[by_day["공식"] == "A 수급만 상위 10"].set_index("기준일")
    everyone = by_day.loc[by_day["공식"] == "전체 후보 (기준선)"].set_index("기준일")
    summary_rows = []
    for rule, group in by_day.groupby("공식", sort=False):
        group = group.set_index("기준일")
        row = {"공식": rule, "설명": RULES[rule]}
        for months in HORIZONS:
            column = f"{months}개월 평균(%)"
            values = group[column].dropna()
            row[f"{months}개월 기준일 수"] = len(values)
            row[f"{months}개월 평균(%)"] = values.mean()
            row[f"{months}개월 최악 기준일(%)"] = values.min()
            row[f"{months}개월 A보다 나은 기준일"] = int((values > baseline[column].reindex(values.index)).sum())
            row[f"{months}개월 전체후보보다 나은 기준일"] = int((values > everyone[column].reindex(values.index)).sum())
            # Each stock against its own market index, so a KOSPI-vs-KOSDAQ swing does not decide the ranking.
            excess = group[f"{months}개월 초과(%)"].reindex(values.index)
            row[f"{months}개월 시장 대비 초과 평균(%p)"] = excess.mean()
            row[f"{months}개월 시장 대비 최악(%p)"] = excess.min()
        row["코스피 종목 비중(%)"] = group["코스피비중"].mean()
        summary_rows.append(row)
    summary = pd.DataFrame(summary_rows)

    output = OUTPUT / f"후보공식_비교_실행{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        summary.to_excel(writer, "요약", index=False)
        for months in HORIZONS:
            by_day.pivot(index="공식", columns="기준일", values=f"{months}개월 평균(%)").reindex(list(RULES)).to_excel(
                writer, f"기준일별 {months}개월"
            )
            by_day.pivot(index="공식", columns="기준일", values=f"{months}개월 초과(%)").reindex(list(RULES)).to_excel(
                writer, f"기준일별 {months}개월 시장대비"
            )
        pd.DataFrame(regime_rows).to_excel(writer, "시장 상태", index=False)
        detail.to_excel(writer, "종목별 상세", index=False)
        pd.DataFrame({
            "항목": ["사용한 결과 파일", "수익률 기준", "주의"],
            "값": [
                ", ".join(path.name for path in runs.values()),
                "기준일 종가 대비 1·3개월 뒤 종가 (기간이 다 지나야 계산, 기간 안 액면분할이면 제외)",
                "기준일이 적고 기간이 겹칠 수 있음. 오래된 기준일은 이후 상장폐지 종목이 빠짐(생존 편향)",
            ],
        }).to_excel(writer, "설명", index=False)
    return output


if __name__ == "__main__":
    path = compare()
    print(path)
    pd.set_option("display.width", 250)
    summary = pd.read_excel(path, "요약")
    for months in HORIZONS:
        columns = ["공식", f"{months}개월 기준일 수", f"{months}개월 평균(%)", f"{months}개월 최악 기준일(%)",
                   f"{months}개월 시장 대비 초과 평균(%p)", f"{months}개월 시장 대비 최악(%p)"]
        print(summary[columns + (["코스피 종목 비중(%)"] if months == HORIZONS[-1] else [])].round(1).to_string(index=False))
        print(pd.read_excel(path, f"기준일별 {months}개월", index_col=0).round(1).to_string())
        print(pd.read_excel(path, f"기준일별 {months}개월 시장대비", index_col=0).round(1).to_string())
