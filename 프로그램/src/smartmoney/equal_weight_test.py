"""Equal-weight all-tradable-stock benchmark beside v9 (2026-11-17)."""
from __future__ import annotations

import sys
import argparse
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import smartmoney.bear_score as bs
from smartmoney import strategy as S
from smartmoney.bear_score import index_series, portfolio, result_file
from smartmoney.final_test import PERIODS
from smartmoney.strategy_backtest import available_days, picks_by_day, score

AS_OF = pd.Timestamp("2026-09-30")
ROOT = Path(__file__).resolve().parents[2]


def universe_picks(days: list[str]) -> pd.DataFrame:
    rows = []
    for n, day in enumerate(days, 1):
        valuation, supply = S.read_result(result_file(day))
        ctx = S.make_context(valuation, datetime.strptime(day, "%Y-%m-%d").date(), supply=supply)
        frame = ctx.base
        frame = frame[(frame["시총"] >= 1000) & (frame["거래대금20"] >= 5) & frame["현재가"].notna()]
        rows.extend({"기준일": day, "종목코드": str(r.종목코드).zfill(6), "종목명": r.종목명,
                     "시장": r.시장, "기준가(원)": r.현재가, "목표주가(원)": float("nan")}
                    for r in frame.itertuples())
        print(f"모집단 {n}/{len(days)}: {day}, {len(frame)}종목", flush=True)
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--v9-buy-days", action="store_true", help="시장·동일가중을 v9 매수 기준일만으로 계산")
    args = parser.parse_args()
    days, skipped = available_days()
    if skipped:
        print(f"옛 형식 제외 {len(skipped)}일", flush=True)
    strategy = S.load("v9 가치")
    picks = picks_by_day(strategy, days)
    equal = universe_picks(days)
    indexes = {name: series.loc[series.index <= AS_OF] for name, series in index_series().items()}
    cache: dict = {}
    output = []
    day_counts = []
    for label, (first, last) in PERIODS.items():
        bs.FIRST, bs.LAST = first, "2026-09-30"
        period_days = [d for d in days if first <= d <= last]
        part = picks[(picks["기준일"] >= first) & (picks["기준일"] <= last)].reset_index(drop=True)
        buy_days = sorted(part["기준일"].unique())
        day_counts.append(f"{label.split()[0]}: {len(period_days)}개 중 {len(buy_days)}개 매수")
        sample_days = buy_days if args.v9_buy_days else period_days
        all_frame = equal[equal["기준일"].isin(sample_days)].reset_index(drop=True)
        eq = portfolio(all_frame, indexes, cache, method="끝까지 보유(참고)")
        p = eq["포트폴리오"]
        output.append({"전략": "동일가중 시장", "구간": label.split()[0], "누적%": p["누적 수익%(지금까지)"],
                       "최대 낙폭%": p["최대 낙폭%(2023년 말까지)"], "기준일": len(sample_days), "종목건수": len(all_frame)})
        market_same = portfolio(part, indexes, cache, method="끝까지 보유(참고)")["시장"]
        output.append({"전략": "시장(지수, 같은 날)", "구간": label.split()[0],
                       "누적%": market_same["누적 수익%(지금까지)"],
                       "최대 낙폭%": market_same["최대 낙폭%(지금까지)"],
                       "기준일": len(buy_days), "종목건수": None})
        for name, mode, kwargs in (
            ("v9 S0 현금", "현금", {}),
            ("v9 S0 지수", "지수", {}),
            ("v9 S1 끝까지 보유", "현금", {"weighted_lines_override": [], "method_override": "끝까지 보유(참고)"}),
        ):
            table, _ = score(strategy, part, days, indexes, cache, after_sale=mode, **kwargs)
            row = table[(table["전략"] == strategy.이름) & table["구간"].str.startswith(label.split()[0])].iloc[0]
            output.append({"전략": name, "구간": label.split()[0], "누적%": row["누적%"],
                           "최대 낙폭%": row["최대 낙폭%"], "기준일": len(sample_days), "종목건수": row["추천 건수"]})
        print(f"완료 {label}", flush=True)
    raw = pd.DataFrame(output)
    table = raw.pivot(index="전략", columns="구간", values="누적%").reindex(
        ["시장(지수, 같은 날)", "동일가중 시장", "v9 S0 현금", "v9 S0 지수", "v9 S1 끝까지 보유"])
    table["세 구간 합"] = table[["A", "B", "C"]].sum(axis=1).round(1)
    draw = raw.pivot(index="전략", columns="구간", values="최대 낙폭%").reindex(table.index)
    for period in ("A", "B", "C"):
        table[f"{period} 낙폭%"] = draw[period]
    table = table.reset_index().rename(columns={"전략": "비교 대상"})
    deltas = []
    for label, lhs, rhs in (("v9 S1 − 동일가중", "v9 S1 끝까지 보유", "동일가중 시장"),
                            ("동일가중 − 지수 시장", "동일가중 시장", "시장(지수, 같은 날)")):
        vals = (table.set_index("비교 대상").loc[lhs, ["A", "B", "C"]] -
                table.set_index("비교 대상").loc[rhs, ["A", "B", "C"]]).round(1)
        deltas.append({"비교 대상": label, **vals.to_dict(), "세 구간 합": round(float(vals.sum()), 1)})
    table = pd.concat([table, pd.DataFrame(deltas)], ignore_index=True)
    text = "동일가중 비교: 거래 가능한 전 종목(시총 1,000억↑·20일 평균 거래대금 5억↑), 각 기준일 같은 금액 매수·끝까지 보유. 가격 없음·분할 제외, 0.25% 매수 비용 포함.\n"
    text += f"기준일 {len(days)}개; {'v9 매수 기준일만 사용' if args.v9_buy_days else '전체 기준일 사용'}; 지수 자료 대조 결과에 따라 시장 지수 행 해석.\n\n"
    text += "구간별 전체/매수 기준일: " + ", ".join(day_counts) + f" (합계 {sum(int(x.split(': ')[1].split('개')[0]) for x in day_counts)}개/{sum(int(x.split('중 ')[1].split('개')[0]) for x in day_counts)}개 매수)\n\n"
    text += table.to_string(index=False, na_rep="") + "\n"
    suffix = "_v9매수일" if args.v9_buy_days else ""
    path = ROOT / "기록" / "검증기록" / "오늘_실행로그" / f"동일가중_지수비교{suffix}_2026-11-17.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"원본: {path}")


if __name__ == "__main__": main()
