"""과거 기준일 결과 파일에서 v9 가치 추천을 계산해 성과 기록(기록/추천기록.csv)에 채움(2026-10-03, v9로 바꾸며; v7·v6·v5·v4 때도 같은 일을 함).

- 기준일마다 가장 최근 결과 파일의 '고정 통과 전체'(v3 고정 통과 = v4~v9의 고정)에 v9 후보·순서(해외 법인·중국 기업·계속 줄어드는 회사 제외)를 적용해 최대 10개.
- 성과 기록의 목표주가(매도 기준)는 v9 1차 매도가 = 보통 적정가(2차 매도가는 기록 열이 없어 안 들어감).
- 이미 있는 'v9 가치 추천 (3개월)' 행은 같은 기준일이면 바꿈(추천이 0개가 된 날의 옛 행도 지움). v4~v7을 포함한 다른 그룹은 건드리지 않음.
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/backfill_v9.py
"""
from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    from smartmoney import gui_excel as g
    from smartmoney import v4 as rule
    from smartmoney.analysis.opendart import load_api_key
    from smartmoney.analysis.tracking import GROUP_V9, HISTORY_COLUMNS

    key = load_api_key(g.DART_KEY_PATH)
    group = f"{GROUP_V9} (3개월)"
    latest: dict[str, Path] = {}
    for path in (ROOT / "output" / "검증" / "기준일별").glob("스마트머니_분석_*~*_실행*.xlsx"):
        match = re.search(r"(\d{8})~(\d{8})_실행", path.name)
        if not match:
            continue
        start, day = (datetime.strptime(x, "%Y%m%d") for x in match.groups())
        if not 80 <= (day - start).days <= 100:  # 3개월 수급 실행만
            continue
        stamp = day.strftime("%Y-%m-%d")
        if stamp not in latest or path.stat().st_mtime > latest[stamp].stat().st_mtime:
            latest[stamp] = path
    stamp_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    new_rows = []
    processed: set[str] = set()
    for day, path in sorted(latest.items()):
        try:
            sheets = pd.ExcelFile(path).sheet_names
            if "고정 통과 전체" not in sheets:
                continue
            fixed = pd.read_excel(path, sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
            if fixed.empty or "종목코드" not in fixed:
                continue
            value = pd.read_excel(path, sheet_name="가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})
            value["종목코드"] = value["종목코드"].str.zfill(6)
            fixed["종목코드"] = fixed["종목코드"].str.zfill(6)
            fixed = fixed.merge(value[["종목코드", "업종코드"]], on="종목코드", how="left")
            report = str(value["보고서코드"].dropna().iloc[0])
            fiscal = int(value["사업연도"].dropna().iloc[0])
            annual = fiscal if report == "11011" else fiscal - 1
            basis = dict(zip(value["종목코드"], value["재무제표 기준"].astype(str)))
            frame = rule.v4_frame(fixed, key, annual, basis).head(rule.MAX_PICKS)
            processed.add(day)
        except Exception as exc:
            print(f"{day}: 건너뜀 — {exc}")
            continue
        for r in frame.to_dict("records"):
            new_rows.append({
                "기준일": day, "기록시각": stamp_now, "그룹": group, "순위": r["순위"], "종목코드": r["종목코드"],
                "종목명": r["종목명"], "기준가(원)": r["현재종가(원)"], "수급가격점수": float("nan"), "가치점수": float("nan"),
                "최종점수": r["순위 합"], "상승여력(%)": r.get("저평가 여유(%)"), "목표주가(원)": r["1차 매도가(원)"],
            })
        print(f"{day}: {len(frame)}개")
    new = pd.DataFrame(new_rows, columns=HISTORY_COLUMNS)
    history = ROOT / g.HISTORY_PATH
    old = pd.read_csv(history, dtype={"종목코드": str, "기준일": str}, encoding="utf-8-sig")
    old = old.loc[~((old["그룹"] == group) & old["기준일"].isin(processed))]
    pd.concat([old, new], ignore_index=True).to_csv(history, index=False, encoding="utf-8-sig")
    print(f"기록: {len(new)}행, 기준일 {new['기준일'].nunique()}개 → {history.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
