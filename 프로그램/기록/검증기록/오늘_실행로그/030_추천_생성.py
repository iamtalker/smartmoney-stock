"""030: 009 고정 기준일에서 v9와 저평가여유 >= 10 추천을 엔진으로 재현한다."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from copy import deepcopy
import json
from pathlib import Path
import re
import traceback

import numpy as np
import pandas as pd

from smartmoney import strategy
from smartmoney.bear_score import result_file

LOG = Path(__file__).resolve().parent
ROOT = LOG.parents[2]
DAYS_PATH = LOG / "009_기준선_기준일_75개.json"
BASELINE_PATH = LOG / "009_기준선_추천_537건.csv"
BASE_OUT = LOG / "030_추천_기준.csv"
X10_OUT = LOG / "030_추천_실험.csv"
DROPPED_OUT = LOG / "030_빠진종목.csv"
REPORT_OUT = LOG / "030_재현.json"
PRICE_COLUMNS = ["기준일", "종목코드", "종목명", "시장", "기준가(원)", "목표주가(원)", "매도1", "매도2"]


def x10_spec():
    """메모리 복사본에서 E·F 감정사 조건만 저평가여유 >= 10으로 바꾼다."""
    from smartmoney import strategy_catalog as catalog

    base = strategy.load("v9 가치")
    data = deepcopy(base.to_dict())
    if not all(key in data["정의"] for key in ("E", "F")):
        raise ValueError("v9 spec의 E·F 정의를 찾지 못했습니다.")
    data["정의"].pop("F")
    data["정의"]["E"] = "저평가여유 >= 10"
    # E·F 이외의 글자·순서는 보존하면서 F 조건 기호만 제거한다.
    data["거르기"] = re.sub(r"\s+and\s+F(?=\s|$)", "", data["거르기"])
    conditions = deepcopy(data.get("조건", []))
    e_rows = [c for c in conditions if c.get("기호") == "E"]
    if len(e_rows) != 1 or sum(c.get("기호") == "F" for c in conditions) != 1:
        raise ValueError("v9 조건 리스트의 E·F 행 구성이 예상과 다릅니다.")
    conditions = [c for c in conditions if c.get("기호") != "F"]
    e = next(c for c in conditions if c.get("기호") == "E")
    e["종류"], e["값"], e["부정"] = "저평가", {"x": 10}, False
    data["조건"] = conditions

    # 카탈로그의 기본 '저평가'는 > 이므로, 이 실행의 메모리 사본만 >= 경계로 컴파일한다.
    previous = catalog.CONDITIONS["저평가"]
    catalog.CONDITIONS["저평가"] = (previous[0], "두 감정사 중 낮은 쪽 여유가 10% 이상",
                                     "저평가여유 >= {x}", previous[3])
    try:
        compiled_defs, compiled_filter = catalog.compile_conditions(conditions)
    finally:
        catalog.CONDITIONS["저평가"] = previous
    if compiled_defs != data["정의"] or compiled_filter != data["거르기"]:
        raise ValueError("X10 조건 리스트에서 컴파일한 정의/거르기 식이 spec과 일치하지 않습니다.")
    result = strategy.Strategy.from_dict(data)
    problems = strategy.check(result)
    if problems:
        raise ValueError("X10 식 검사 실패: " + " / ".join(problems))
    # 나머지 전략 규칙은 복사본에서 그대로여야 한다.
    for key in ("뒤로", "순서", "최대", "매도"):
        if data[key] != base.to_dict()[key]:
            raise ValueError(f"X10에서 허용되지 않은 spec 변경: {key}")
    return result


def engine_day(day: str):
    """021과 동일하게 해당 일 평가 원본에서 캐시 없이 v9/X10을 각각 실행한다."""
    path = result_file(day)
    if path is None:
        raise FileNotFoundError(f"{day}: 기준일 평가 원본 엑셀 없음")
    valuation, supply = strategy.read_result(path)
    ctx = strategy.make_context(valuation, pd.Timestamp(day).date(), supply=supply)
    v9 = strategy.load("v9 가치")
    x10 = x10_spec()
    frames = {}
    for name, spec in (("v9", v9), ("X10", x10)):
        frame = strategy.run(spec, ctx)
        if frame.empty:
            frames[name] = pd.DataFrame()
            continue
        frame = frame.copy()
        frame["종목코드"] = frame["종목코드"].astype(str).str.zfill(6)
        frames[name] = frame
    return day, frames["v9"], frames["X10"], path.name


def recommendations(day: str, frame: pd.DataFrame, maximum: int) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame(columns=PRICE_COLUMNS + ["순위", "저평가여유"])
    chosen = frame.loc[frame["순위"].le(maximum)].copy()
    result = pd.DataFrame({
        "기준일": day,
        "종목코드": chosen["종목코드"].astype(str).str.zfill(6),
        "종목명": chosen["종목명"],
        "시장": chosen["시장"],
        "기준가(원)": chosen["현재가"],
        "목표주가(원)": chosen["목표주가"],
        "매도1": chosen["매도1"],
        "매도2": chosen["매도2"],
        "순위": chosen["순위"].astype(int),
        "저평가여유": chosen["저평가여유"],
    })
    return result.reset_index(drop=True)


def ranked_count(frame: pd.DataFrame, maximum: int) -> int:
    """순위 열이 없는 빈 엔진 결과도 집계에서 0건으로 처리한다."""
    if frame.empty or "순위" not in frame.columns:
        return 0
    return int(frame["순위"].le(maximum).sum())


def number_equal(left, right) -> bool:
    a, b = pd.to_numeric(pd.Series([left]), errors="coerce").iloc[0], pd.to_numeric(pd.Series([right]), errors="coerce").iloc[0]
    if pd.isna(a) and pd.isna(b):
        return True
    return bool(pd.notna(a) and pd.notna(b) and np.isclose(float(a), float(b), rtol=0, atol=1e-9))


def compare_day(engine: pd.DataFrame, original: pd.DataFrame, day: str) -> dict:
    e = engine.loc[engine["기준일"].eq(day)].sort_values("순위")
    o = original.loc[original["기준일"].eq(day)].copy()
    o["순위"] = range(1, len(o) + 1)
    fields = ["종목코드", "기준가(원)", "매도1", "매도2"]
    mismatches = []
    max_len = max(len(e), len(o))
    for i in range(max_len):
        er = e.iloc[i] if i < len(e) else None
        orow = o.iloc[i] if i < len(o) else None
        differences = []
        if er is None or orow is None:
            differences.append("행수")
        else:
            if str(er["종목코드"]).zfill(6) != str(orow["종목코드"]).zfill(6):
                differences.append("종목코드")
            for col in fields[1:]:
                if not number_equal(er[col], orow[col]):
                    differences.append(col)
        if differences:
            mismatches.append({"순위": i + 1,
                               "엔진": None if er is None else {c: json_value(er.get(c)) for c in fields},
                               "009": None if orow is None else {c: json_value(orow.get(c)) for c in fields},
                               "차이": differences})
    return {"기준일": day, "추천수_엔진": len(e), "추천수_009": len(o),
            "완전일치": len(e) == len(o) and not mismatches, "차이행": mismatches}


def json_value(value):
    if pd.isna(value):
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    return value.item() if isinstance(value, np.generic) else value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    days = json.loads(DAYS_PATH.read_text(encoding="utf-8"))
    original = pd.read_csv(BASELINE_PATH, dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    original["종목코드"] = original["종목코드"].str.zfill(6)
    original["순위"] = original.groupby("기준일", sort=False).cumcount() + 1
    statuses, v9_frames, x10_frames = {}, {}, {}
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(engine_day, day): day for day in days}
        for index, future in enumerate(as_completed(futures), 1):
            day = futures[future]
            try:
                out_day, v9, x10, source = future.result()
                statuses[day] = {"상태": "성공", "원본파일": source}
                v9_frames[day], x10_frames[day] = v9, x10
                print(f"추천 생성 {index}/{len(days)}: {day} (v9 {len(v9)}, X10 {len(x10)})", flush=True)
            except Exception as exc:
                statuses[day] = {"상태": "실패", "오류": f"{type(exc).__name__}: {exc}",
                                 "추적": traceback.format_exc()}
                print(f"추천 생성 실패 {index}/{len(days)}: {day}: {exc}", flush=True)

    base_tables, x10_tables, dropped_rows = [], [], []
    comparisons, mismatch_rows = [], []
    for day in days:
        if day not in v9_frames:
            comparisons.append({"기준일": day, "완전일치": False, "상태": statuses[day]["상태"]})
            continue
        v9, x10 = v9_frames[day], x10_frames[day]
        vb = recommendations(day, v9, 10)
        xb = recommendations(day, x10, 10)
        base_tables.append(vb)
        x10_tables.append(xb)
        x10_codes = set(x10["종목코드"].astype(str).str.zfill(6)) if not x10.empty else set()
        if not v9.empty:
            missed = v9.loc[v9["순위"].le(10) & ~v9["종목코드"].isin(x10_codes)]
            for _, row in missed.iterrows():
                dropped_rows.append({"기준일": day, "종목코드": str(row["종목코드"]).zfill(6),
                                     "종목명": row["종목명"], "v9순위": int(row["순위"]),
                                     "저평가여유": json_value(row.get("저평가여유")),
                                     "현금감정사": json_value(row.get("현금감정사")),
                                     "이익감정사": json_value(row.get("이익감정사"))})
        comparison = compare_day(pd.concat([t for t in base_tables if not t.empty], ignore_index=True)
                                 if any(not t.empty for t in base_tables) else pd.DataFrame(columns=PRICE_COLUMNS + ["순위"]),
                                 original, day)
        comparisons.append(comparison)
        if comparison["차이행"]:
            mismatch_rows.append({"기준일": day, "차이행": comparison["차이행"]})

    base_all = pd.concat(base_tables, ignore_index=True) if base_tables else pd.DataFrame(columns=PRICE_COLUMNS + ["순위", "저평가여유"])
    x10_all = pd.concat(x10_tables, ignore_index=True) if x10_tables else pd.DataFrame(columns=PRICE_COLUMNS + ["순위", "저평가여유"])
    dropped = pd.DataFrame(dropped_rows, columns=["기준일", "종목코드", "종목명", "v9순위", "저평가여유", "현금감정사", "이익감정사"])
    base_all.to_csv(BASE_OUT, index=False, encoding="utf-8-sig", columns=PRICE_COLUMNS + ["순위", "저평가여유"])
    x10_all.to_csv(X10_OUT, index=False, encoding="utf-8-sig", columns=PRICE_COLUMNS + ["순위", "저평가여유"])
    dropped.to_csv(DROPPED_OUT, index=False, encoding="utf-8-sig")

    successes = [x for x in comparisons if x.get("상태", "성공") == "성공" and "완전일치" in x]
    representative = next((x for x in successes if x["추천수_엔진"] == 10 and x["완전일치"]), None)
    by_day_counts = [{"기준일": day,
                      "v9추천수": ranked_count(v9_frames[day], 10),
                      "X10추천수": ranked_count(x10_frames[day], 10)}
                     for day in days if day in v9_frames]
    report = {
        "입력": {"기준일수": len(days), "009추천행수": len(original), "가격상한": "2026-09-30"},
        "X10_spec검사": {"정의·조건리스트_일치": True, "거르기": "저평가여유 >= 10",
                         "교체조건": "E·F 현금감정사 > 0 및 이익감정사 > 0 → 저평가여유 >= 10",
                         "기타순서·뒤로·최대·매도": "원본 v9 복사본에서 보존"},
        "원본평가상태": statuses,
        "대조": {"성공일수": len(successes), "엔진_v9와009_순위·기준가·매도1·매도2_완전일치일수":
                 sum(bool(x["완전일치"]) for x in successes),
                 "대표날짜": representative, "집합불일치행_전체": mismatch_rows,
                 "전체기준일_일치집계": {"성공일": len(successes), "완전일치일": sum(bool(x["완전일치"]) for x in successes),
                                       "불일치일": sum(not bool(x["완전일치"]) for x in successes)},
                 "기준일별추천수": by_day_counts},
        "GUI후보대조": {"수행": False,
                      "한계": "gui_excel.py/v4.py의 화면 추천 파이프라인은 이 엔진 입력 평가 엑셀을 그대로 받아 후보 목록을 재현하는 안정된 호출 인터페이스가 확인되지 않아 직접 비교하지 않음. 021 엔진 재확인 및 009 동결 기준선과의 대조 결과를 대신 기록하며, 021에서 사전 등록된 533 대 537 및 코메론 4건 차이를 별도 한계로 유지한다."},
        "요약": {"실패기준일": [d for d in days if d not in v9_frames], "v9추천행수": len(base_all),
                 "X10추천행수": len(x10_all), "v9상위10중X10에서빠진행수": len(dropped)},
    }
    REPORT_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report["요약"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()

