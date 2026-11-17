"""기록된 v9 실전 추천을 종목 가격 및 시장 지수와 비교한다(읽기 전용).

실전과 과거 채움은 기록시각-기준일이 0~7일이면 실전, 나머지는 백필로 나눈다.
추천기록.csv만 읽고 최신 종가·지수를 붙이며 프로그램 기능이나 성과 기록은 수정하지 않는다.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.bear_score import INDEX_NAME, index_series, result_file
from smartmoney.analysis.tracking import _closes


ROOT = Path(__file__).resolve().parents[2]
CSV = ROOT / "기록" / "추천기록.csv"
GROUP = "v9 가치 추천 (3개월)"


def main() -> None:
    records = pd.read_csv(CSV, dtype={"종목코드": str}, encoding="utf-8-sig")
    records = records[records["그룹"] == GROUP].copy()
    records["기준일"] = pd.to_datetime(records["기준일"], errors="coerce")
    records["기록시각"] = pd.to_datetime(records["기록시각"], errors="coerce")
    records["기록차이일"] = (records["기록시각"].dt.normalize() - records["기준일"]).dt.days
    records["자료"] = records["기록차이일"].between(0, 7).map({True: "실전", False: "백필"})
    indexes = index_series()
    as_of = max(series.index.max() for series in indexes.values() if len(series))
    market_by_day: dict[str, dict[str, str]] = {}
    results = []
    for _, row in records.iterrows():
        day = row["기준일"].strftime("%Y-%m-%d")
        if day not in market_by_day:
            market_by_day[day] = {}
            path = result_file(day)
            if path is not None:
                try:
                    raw = pd.read_excel(path, sheet_name="가치평가 전체", header=1,
                                        dtype={"종목코드": str})
                    market_by_day[day] = dict(zip(raw["종목코드"].str.zfill(6), raw["시장"].astype(str)))
                except (ValueError, OSError, KeyError):
                    pass
        code = str(row["종목코드"]).zfill(6)
        try:
            closes, breaks = _closes(code)
            valid = [(pd.Timestamp(d), float(close)) for d, close in closes
                     if d and close and pd.Timestamp(d) <= as_of]
            if not valid or any(pd.Timestamp(b) > pd.Timestamp(day) for b in breaks):
                continue
            close_dates, close_values = zip(*valid)
            base = float(row["기준가(원)"])
            if not base:
                continue
            price_return = (close_values[-1] / base - 1) * 100
            market_name = market_by_day[day].get(code, "KOSPI")
            index_name = INDEX_NAME.get(market_name.upper(), "코스피")
            series = indexes[index_name].reindex(pd.date_range(pd.Timestamp(day), as_of, freq="B"), method="ffill").dropna()
            if len(series) < 2:
                continue
            index_return = (series.iloc[-1] / series.iloc[0] - 1) * 100
            results.append({"기준일": day, "자료": row["자료"], "종목코드": code,
                            "종목명": row["종목명"], "수익률%": price_return,
                            "시장": index_name, "시장수익률%": index_return,
                            "초과%p": price_return - index_return})
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            continue
    detail = pd.DataFrame(results)
    if detail.empty:
        raise RuntimeError("가격과 지수를 연결할 수 있는 추천 기록이 없습니다.")
    summary = (detail.groupby(["기준일", "자료"], sort=True)
               .agg(종목수=("종목코드", "count"), 종목평균수익률=("수익률%", "mean"),
                    같은기간지수평균수익률=("시장수익률%", "mean"), 평균초과=("초과%p", "mean"))
               .reset_index())
    for column in ("종목평균수익률", "같은기간지수평균수익률", "평균초과"):
        summary[column] = summary[column].round(1)
    print(f"기준일: {summary['기준일'].min()} ~ {summary['기준일'].max()} / 가격 기준일: {as_of.date()}")
    print(summary.to_string(index=False))
    print("\n한계: 과거 채움은 실전 추적과 구분했습니다. 현재 실전 표본은 2026-10-01부터 7개 기준일뿐이며,")
    print("성과 결론용이 아니라 추적 시작용입니다. 수수료·세금 및 배당은 반영하지 않았습니다.")


if __name__ == "__main__":
    main()
