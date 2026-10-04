"""생존 편향 크기 점검(2026-09-27): 2020-04 이후 상장폐지 회사 중 v3/v4 고정의 필수 조건을 통과했을 회사 수.

필수 조건(폐지 직전 사업연도 기준): 10년(자료 최소 7년) 동안 영업적자 0년, 오너어닝이 80% 이상 연도에서 플러스.
감정사·거래대금·선택 조건은 세지 않음(필수만으로도 통과가 드물면 편향이 작다는 뜻 — 통과 수는 상한).
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/delisted_check.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
ROOT = Path(__file__).resolve().parents[2]
KEEP = {"부실(손실로 끝남)", "합병·자진(보통 이익으로 끝남)", "기타"}


def main() -> None:
    from smartmoney import gui_excel as g
    from smartmoney.analysis.opendart import load_api_key
    from smartmoney.diagnose import _ten_years

    key = load_api_key(g.DART_KEY_PATH)
    listing = pd.read_csv(ROOT / "기록" / "참고" / "KIND_상장폐지현황.csv", dtype={"종목코드": str})
    listing["종목코드"] = listing["종목코드"].str.zfill(6)
    listing = listing[(listing["폐지일자"] >= "2020-04-01") & listing["분류"].isin(KEEP)]
    rows = []
    for r in listing.to_dict("records"):
        day = pd.Timestamp(r["폐지일자"])
        annual = day.year - 1 if day.month > 3 else day.year - 2  # 폐지 전에 나온 마지막 사업보고서
        verdict, years = "자료 없음", 0
        try:
            table = _ten_years(key, r["종목코드"], annual, "")
            ops = pd.to_numeric(table["영업이익(억원)"], errors="coerce").dropna() if len(table) else pd.Series(dtype=float)
            oe = pd.to_numeric(table["오너어닝(억원)"], errors="coerce").dropna() if len(table) else pd.Series(dtype=float)
            years = len(ops)
            if years < 7:
                verdict = f"자료 {years}년(7년 미만)"
            elif (ops <= 0).any():
                verdict = "영업적자 있음"
            elif len(oe) and (oe > 0).sum() < math.ceil(len(oe) * 0.8):
                verdict = "오너어닝 80% 미달"
            else:
                verdict = "필수 통과"
        except Exception as exc:
            verdict = f"오류: {str(exc)[:40]}"
        rows.append({"회사": r["회사명"], "분류": r["분류"], "폐지일자": r["폐지일자"], "판정": verdict, "연수": years})
    out = pd.DataFrame(rows)
    out.to_csv(ROOT / "output" / "검증" / "상장폐지_고정점검.csv", index=False, encoding="utf-8-sig")
    print(pd.crosstab(out["분류"], out["판정"]).to_string())
    passed = out[out["판정"] == "필수 통과"]
    print(f"\n필수 통과 {len(passed)}개:")
    print(passed.to_string(index=False))


if __name__ == "__main__":
    main()
