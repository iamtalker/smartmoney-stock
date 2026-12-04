"""기록된 v9 실전 추천을 종목 가격 및 시장 지수와 비교한다.

기본 실행(인자 없음)은 읽기 전용으로 기존과 같이 요약만 출력한다.
실전과 과거 채움은 기록시각-기준일이 0~7일이면 실전, 나머지는 백필로 나눈다.

--snapshot : 실전 v9 추천을 기록/실전추적/YYYY-MM-DD_v9.csv 로 고정 저장하고 장부.csv에 한 줄 남긴다.
             이미 있는 날짜 파일은 덮어쓰지 않고 오류로 멈춘다. --date로 한 날짜만 고를 수 있다.
--report   : 저장된 스냅샷마다 추천 당시 종가 대비 최신 종가 수익률과 같은 기간 코스피 수익률을 비교하고
             stdout과 기록/실전추적/성적_최신.csv 로 낸다.

추천기록.csv는 읽기만 하며 어떤 경우에도 수정하지 않는다.
"""
from __future__ import annotations

import argparse
import csv
from copy import deepcopy
import hashlib
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney.bear_score import INDEX_NAME, index_series, result_file
from smartmoney.analysis.tracking import _closes
from smartmoney import strategy
from smartmoney.paths import export_dir


ROOT = Path(__file__).resolve().parents[2]
CSV = ROOT / "기록" / "추천기록.csv"
GROUP = "v9 가치 추천 (3개월)"
SNAP_DIR = ROOT / "기록" / "실전추적"
LEDGER = SNAP_DIR / "장부.csv"
REPORT_CSV = SNAP_DIR / "성적_최신.csv"
# 추천기록.csv에는 매도2·PBR 열이 없다. 목표주가(원)은 v9 기록에서 1차 매도가다(tracking.py 주석).
SNAP_COLUMNS = ["기준일", "기록시각", "순위", "종목코드", "종목명", "추천 당시 종가", "매도1", "매도2",
                "PBR", "그날 코스피 종가", "상위3", "저PBR", "재구성"]
LEDGER_COLUMNS = ["기준일", "파일명", "SHA-256", "종목수", "만든시각"]


def main() -> None:
    parser = argparse.ArgumentParser(description="v9 실전 추천 추적(기본: 요약 출력만)")
    parser.add_argument("--snapshot", action="store_true", help="실전 v9 추천을 날짜별 파일로 고정 저장")
    parser.add_argument("--date", help="--snapshot과 함께: 저장할 기준일 한 개 (YYYY-MM-DD)")
    parser.add_argument("--report", action="store_true", help="저장된 스냅샷의 지금까지 성적 출력")
    parser.add_argument("--backfill-pbr", action="store_true", help="기존 v9 날짜의 저PBR 스냅샷을 재구성=1로 채움")
    args = parser.parse_args()
    if args.date and not args.snapshot:
        parser.error("--date는 --snapshot과 함께 쓰세요.")
    if args.snapshot:
        snapshot(args.date)
    if args.report:
        report()
    if args.backfill_pbr:
        backfill_pbr()
    if not args.snapshot and not args.report and not args.backfill_pbr:
        show_summary()


PBR_LIMIT = 0.606745


def auto_snapshot(day: str) -> None:
    """최근 기준일의 v9 및 PBR<=0.606745 추천을 없을 때만 실전 기록한다."""
    target = date.fromisoformat(day)
    age = (date.today() - target).days
    if not 0 <= age <= 7:
        return
    live = _live_records()
    v9_path = SNAP_DIR / f"{day}_v9.csv"
    if not v9_path.exists() and (live["기준일"] == pd.Timestamp(day)).any():
        snapshot(day)
    pbr_path = SNAP_DIR / f"{day}_저PBR.csv"
    if not pbr_path.exists():
        _save_pbr_snapshot(day, reconstructed=0)


def _evaluation_file(day: str) -> Path | None:
    """그날의 추천 엑셀(실제 추천에 쓴 자료)이 있으면 그것, 없으면 검증용 저장 평가.
    bear_score.result_file은 과거 검증의 입력이라 바꾸지 않는다."""
    found = list((export_dir() / "추천").glob(f"추천종목_{day}기준*.xlsx"))
    return max(found, key=lambda f: f.stat().st_mtime) if found else result_file(day)


def _save_pbr_snapshot(day: str, reconstructed: int) -> None:
    path = SNAP_DIR / f"{day}_저PBR.csv"
    if path.exists():
        return
    source = _evaluation_file(day)
    if source is None:
        raise FileNotFoundError(f"{day}: 기준일 평가 엑셀을 찾을 수 없습니다")
    valuation, supply = strategy.read_result(source)
    context = strategy.make_context(valuation, date.fromisoformat(day), supply=supply)
    spec = deepcopy(strategy.load("v9 가치").to_dict())
    spec["정의"]["K"] = f"PBR <= {PBR_LIMIT}"
    spec["거르기"] += " and K"
    frame = strategy.run(strategy.Strategy.from_dict(spec), context)
    if not frame.empty:
        frame = frame.loc[frame["순위"].le(10)].sort_values("순위").head(10)
    kospi = index_series()["코스피"]
    index_close = _index_on_or_before(kospi, pd.Timestamp(day))
    made_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    out = []
    for _, row in frame.iterrows():
        out.append({
            "기준일": day, "기록시각": made_at, "순위": int(row["순위"]),
            "종목코드": str(row["종목코드"]).zfill(6), "종목명": row["종목명"],
            "추천 당시 종가": row["현재가"],
            "매도1": round(float(row["매도1"])) if pd.notna(row.get("매도1")) else "",
            "매도2": round(float(row["매도2"])) if pd.notna(row.get("매도2")) else "",
            "PBR": float(row["PBR"]), "그날 코스피 종가": index_close if index_close is not None else "",
            "상위3": 1 if int(row["순위"]) <= 3 else 0, "저PBR": 1, "재구성": reconstructed,
        })
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    with open(path, "x", encoding="utf-8-sig", newline="") as handle:
        pd.DataFrame(out, columns=SNAP_COLUMNS).to_csv(handle, index=False)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    _append_ledger([day, path.name, digest, len(out), made_at])


def backfill_pbr() -> None:
    """기존 v9 스냅샷 기준일 중 저PBR 파일이 없는 날짜만 재구성한다."""
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    days = sorted(path.name.removesuffix("_v9.csv") for path in SNAP_DIR.glob("*_v9.csv"))
    for day in days:
        target = SNAP_DIR / f"{day}_저PBR.csv"
        if target.exists():
            continue
        _save_pbr_snapshot(day, reconstructed=1)


def _v9_records() -> pd.DataFrame:
    """추천기록.csv의 v9 그룹 전체(실전+백필). 파일은 읽기만 한다."""
    records = pd.read_csv(CSV, dtype={"종목코드": str}, encoding="utf-8-sig")
    records = records[records["그룹"] == GROUP].copy()
    records["기준일"] = pd.to_datetime(records["기준일"], errors="coerce")
    records["기록시각"] = pd.to_datetime(records["기록시각"], errors="coerce")
    records["기록차이일"] = (records["기록시각"].dt.normalize() - records["기준일"]).dt.days
    return records


def _live_records() -> pd.DataFrame:
    """실전 분류(기록시각-기준일 0~7일) 행만."""
    records = _v9_records()
    return records[records["기록차이일"].between(0, 7)].copy()


def _index_on_or_before(series: pd.Series, day: pd.Timestamp) -> float | None:
    """day 이하의 가장 가까운 지수 종가. 4일 넘게 떨어진 값이면 없는 것으로 본다."""
    found = series.loc[:day]
    if found.empty or (day - found.index[-1]).days > 4:
        return None
    return float(found.iloc[-1])


def snapshot(only: str | None = None) -> None:
    live = _live_records()
    days = sorted(live["기준일"].dropna().dt.strftime("%Y-%m-%d").unique())
    if only:
        if only not in days:
            raise SystemExit(f"실전 분류 기록이 없는 기준일입니다: {only}")
        days = [only]
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    targets = {day: SNAP_DIR / f"{day}_v9.csv" for day in days}
    existing = [path.name for path in targets.values() if path.exists()]
    if existing:
        raise SystemExit("이미 있는 스냅샷은 덮어쓰지 않습니다. 멈춤: " + ", ".join(existing))
    kospi = index_series()["코스피"]
    made_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for day in days:
        rows = live[live["기준일"] == pd.Timestamp(day)].sort_values("순위")
        index_close = _index_on_or_before(kospi, pd.Timestamp(day))
        out = []
        for _, row in rows.iterrows():
            target = row["목표주가(원)"]
            out.append({
                "기준일": day,
                "기록시각": row["기록시각"].strftime("%Y-%m-%d %H:%M:%S"),
                "순위": int(row["순위"]),
                "종목코드": str(row["종목코드"]).zfill(6),
                "종목명": row["종목명"],
                "추천 당시 종가": row["기준가(원)"],
                "매도1": round(float(target)) if pd.notna(target) else "",
                "매도2": "",
                "PBR": "",
                "그날 코스피 종가": index_close if index_close is not None else "",
                "상위3": 1 if int(row["순위"]) <= 3 else 0,
                "저PBR": "",
                "재구성": 0,
            })
        path = targets[day]
        # mode "x": 이미 있으면 여기서 FileExistsError로 멈춘다(덮어쓰기 금지).
        with open(path, "x", encoding="utf-8-sig", newline="") as handle:
            pd.DataFrame(out, columns=SNAP_COLUMNS).to_csv(handle, index=False)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        _append_ledger([day, path.name, digest, len(out), made_at])
        print(f"저장: {path} ({len(out)}종목, sha256 {digest[:12]}...)")


def _append_ledger(row: list) -> None:
    new = not LEDGER.exists()
    with open(LEDGER, "a", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        if new:
            writer.writerow(LEDGER_COLUMNS)
        writer.writerow(row)


def report() -> None:
    files = sorted(SNAP_DIR.glob("*_v9.csv"))
    if not files:
        raise SystemExit("스냅샷이 없습니다. 먼저 --snapshot을 실행하세요.")
    indexes = index_series()
    kospi = indexes["코스피"]
    as_of = max(series.index.max() for series in indexes.values() if len(series))
    detail = []
    missing = 0
    for path in files:
        snap = pd.read_csv(path, dtype={"종목코드": str}, encoding="utf-8-sig")
        for _, row in snap.iterrows():
            day = pd.Timestamp(row["기준일"])
            code = str(row["종목코드"]).zfill(6)
            base = float(row["추천 당시 종가"])
            index_base = float(row["그날 코스피 종가"]) if pd.notna(row["그날 코스피 종가"]) else None
            try:
                closes, breaks = _closes(code)
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                closes, breaks = [], []
            valid = [(pd.Timestamp(d), float(c)) for d, c in closes if d and c and pd.Timestamp(d) <= as_of]
            if not valid or not base or any(pd.Timestamp(b) > day for b in breaks) or not index_base:
                missing += 1
                continue
            latest = valid[-1][1]
            index_latest = _index_on_or_before(kospi, as_of)
            if index_latest is None:
                missing += 1
                continue
            ret = (latest / base - 1) * 100
            index_ret = (index_latest / index_base - 1) * 100
            detail.append({
                "구분": "종목", "묶음": "", "기준일": day.strftime("%Y-%m-%d"), "종목코드": code,
                "종목명": row["종목명"], "수익률%": round(ret, 1), "같은기간 코스피%": round(index_ret, 1),
                "초과%p": round(ret - index_ret, 1), "상위3": int(row["상위3"]),
                "저PBR": "" if pd.isna(row["저PBR"]) else int(row["저PBR"]),
                "재구성": int(row["재구성"]), "종목수": 1,
            })
    if not detail:
        raise SystemExit("가격과 지수를 연결할 수 있는 스냅샷 종목이 없습니다.")
    table = pd.DataFrame(detail)
    # 묶음 평균: 전체 / 상위3 / 저PBR(PBR을 기록하지 않아 항상 빈 값 → 계산 불가)
    summaries = []
    groups = [("전체", table), ("상위3", table[table["상위3"] == 1])]
    pbr_known = table[table["저PBR"] != ""]
    groups.append(("저PBR", pbr_known[pbr_known["저PBR"] == 1]))
    for name, frame in groups:
        if frame.empty:
            summaries.append({"구분": "묶음", "묶음": name, "기준일": "", "종목코드": "", "종목명": "",
                              "수익률%": "", "같은기간 코스피%": "", "초과%p": "", "상위3": "", "저PBR": "",
                              "재구성": "", "종목수": 0})
            continue
        summaries.append({"구분": "묶음", "묶음": name, "기준일": "", "종목코드": "", "종목명": "",
                          "수익률%": round(frame["수익률%"].mean(), 1),
                          "같은기간 코스피%": round(frame["같은기간 코스피%"].mean(), 1),
                          "초과%p": round(frame["초과%p"].mean(), 1), "상위3": "", "저PBR": "",
                          "재구성": "", "종목수": len(frame)})
    per_day = (table.groupby("기준일", sort=True)
               .agg(종목수=("종목코드", "count"), 수익률=("수익률%", "mean"),
                    코스피=("같은기간 코스피%", "mean"), 초과=("초과%p", "mean"), 재구성=("재구성", "sum"))
               .round(1).reset_index())
    print(f"가격 기준일: {as_of.date()} / 스냅샷 {len(files)}개 / 연결 못 한 종목 {missing}개")
    print("\n[기준일별 평균]")
    print(per_day.to_string(index=False))
    print("\n[묶음 평균]")
    print(pd.DataFrame(summaries)[["묶음", "종목수", "수익률%", "같은기간 코스피%", "초과%p"]].to_string(index=False))
    _print_pbr_comparison(files, kospi, as_of)
    print("표본: 실전 기준일은 스냅샷 수만큼뿐이며 성과 결론용이 아닙니다. 수수료·세금·배당은 반영하지 않았습니다.")
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    out = pd.concat([table, pd.DataFrame(summaries)], ignore_index=True)
    out.to_csv(REPORT_CSV, index=False, encoding="utf-8-sig")
    print(f"저장: {REPORT_CSV}")


def _print_pbr_comparison(v9_files: list[Path], kospi: pd.Series, as_of: pd.Timestamp) -> None:
    """같은 기준일의 v9·저PBR 종목 평균을 먼저 구한 뒤 날짜 평균끼리 비교한다."""
    index_latest = _index_on_or_before(kospi, as_of)
    if index_latest is None:
        print("\n[v9 / 저PBR 날짜별 비교] 코스피 최신 종가가 없습니다.")
        return

    def measure(path: Path) -> tuple[str, int, dict | None]:
        snap = pd.read_csv(path, dtype={"종목코드": str}, encoding="utf-8-sig")
        if snap.empty:
            day = path.name[:10]
            return day, 0, None
        day = pd.Timestamp(snap.iloc[0]["기준일"]).strftime("%Y-%m-%d")
        count = len(snap)
        values = []
        for _, row in snap.iterrows():
            code = str(row["종목코드"]).zfill(6)
            try:
                base = float(row["추천 당시 종가"])
                index_base = float(row["그날 코스피 종가"])
                closes, breaks = _closes(code)
                valid = [(pd.Timestamp(d), float(c)) for d, c in closes
                         if d and c and pd.Timestamp(d) <= as_of]
                if (not valid or not base or not index_base
                        or any(pd.Timestamp(b) > pd.Timestamp(day) for b in breaks)):
                    continue
                stock_return = (valid[-1][1] / base - 1) * 100
                index_return = (index_latest / index_base - 1) * 100
                values.append((stock_return, index_return, stock_return - index_return))
            except (OSError, ValueError, TypeError, KeyError, IndexError, ZeroDivisionError):
                continue
        if not values:
            return day, count, None
        means = pd.DataFrame(values, columns=["수익률", "코스피", "초과"]).mean().to_dict()
        return day, count, means

    v9_by_day: dict[str, dict] = {}
    for path in v9_files:
        day, count, means = measure(path)
        v9_by_day[day] = {"count": count, "means": means}
    paired: dict[int, list[dict]] = {0: [], 1: []}
    zero_days = {0: 0, 1: 0}
    pbr_files = sorted(SNAP_DIR.glob("*_저PBR.csv"))
    for path in pbr_files:
        day, count, means = measure(path)
        if count == 0:
            # 머리글만 있는 파일: 장부의 만든 시각이 기준일 7일 넘게 뒤면 재구성
            reconstructed = 0
            if LEDGER.exists():
                ledger = pd.read_csv(LEDGER, encoding="utf-8-sig")
                made = ledger.loc[ledger["파일명"] == path.name, "만든시각"]
                if len(made):
                    reconstructed = int((pd.Timestamp(made.iloc[-1]).normalize() - pd.Timestamp(day)).days > 7)
            zero_days[reconstructed] += 1
        else:
            try:
                reconstructed = int(pd.read_csv(path, encoding="utf-8-sig").iloc[0]["재구성"])
            except (OSError, ValueError, KeyError, IndexError):
                reconstructed = 0
        v9 = v9_by_day.get(day)
        if v9 is None or v9["means"] is None or means is None:
            continue
        paired[reconstructed].append({
            "기준일": day, "v9 종목수": v9["count"], "저PBR 종목수": count,
            "v9 수익률%": v9["means"]["수익률"], "v9 코스피%": v9["means"]["코스피"],
            "v9 초과%p": v9["means"]["초과"], "저PBR 수익률%": means["수익률"],
            "저PBR 코스피%": means["코스피"], "저PBR 초과%p": means["초과"],
        })

    print("\n[v9 / 저PBR 기준일별 평균 비교]")
    for reconstructed in (0, 1):
        frame = pd.DataFrame(paired[reconstructed])
        label = "실전(재구성=0)" if reconstructed == 0 else "재구성(1)"
        if frame.empty:
            print(f"{label}: 짝을 이룬 날짜 없음 / 저PBR 0종목 날 {zero_days[reconstructed]}일")
            continue
        print(f"{label}: 날짜 {len(frame)}일 / 저PBR 0종목 날 {zero_days[reconstructed]}일")
        print(frame.round(1).to_string(index=False))
        means = frame.drop(columns=["기준일"]).mean(numeric_only=True).round(1)
        print("날짜 평균:", means.to_dict())


def show_summary() -> None:
    records = _v9_records()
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
