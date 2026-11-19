"""019: v9 순위가 의미 있는지 — 순위별 성과, 묶음 비교, 순위 IC, 생존 종목 비교, 무작위 대조.

입력: 009 표준(기준일 75개, 추천 537건), 2026-09-30 종가 상한, analysis.tracking._closes, bear_score.index_series(코스피).
"""
import json
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from smartmoney.bear_score import index_series
from smartmoney.analysis.tracking import _closes

ROOT = Path(__file__).resolve().parents[3]
LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
CACHE = ROOT / "output" / "전략검증" / "캐시" / "v9_filter_by_day.json"
BOOKS = ROOT / "output" / "검증" / "기준일별"
AS_OF = pd.Timestamp("2026-09-30")
HORIZONS = (3, 6, 12)
REPS = 1000
SEED = 19


def load():
    days = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
    picks = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
    picks["종목코드"] = picks["종목코드"].str.zfill(6)
    picks["순위"] = picks.groupby("기준일", sort=False).cumcount() + 1  # 파일 안 순서 = 순위
    raw = json.loads(CACHE.read_text(encoding="utf-8"))
    surv = {d: [str(c).zfill(6) for c in codes] for d, codes in raw.items()}
    kospi = {name: s.loc[s.index <= AS_OF] for name, s in index_series().items()}["코스피"]
    codes = sorted(set(picks["종목코드"]) | {c for v in surv.values() for c in v})
    prices = {}
    for code in codes:
        closes, breaks = _closes(code)
        s = pd.Series({pd.Timestamp(d): float(c) for d, c in closes if pd.Timestamp(d) <= AS_OF}).sort_index()
        prices[code] = (s, [pd.Timestamp(b) for b in breaks])
    return days, picks, surv, kospi, prices


def fwd(code, base, months, kospi, prices):
    """기준일 종가 → 기준일+months 종가(그 날 이전 마지막 거래일). 수익률(%)과 코스피 대비 초과(%p)."""
    target = base + pd.DateOffset(months=months)
    if target > AS_OF:
        return None, None
    s, breaks = prices.get(code, (pd.Series(dtype=float), []))
    if s.empty or any(base < b <= target for b in breaks):
        return None, None
    pb, pt = s[s.index <= base], s[s.index <= target]
    kb, kt = kospi[kospi.index <= base], kospi[kospi.index <= target]
    if pb.empty or pt.empty or kb.empty or kt.empty:
        return None, None
    if (base - pb.index[-1]).days > 7 or (target - pt.index[-1]).days > 7:
        return None, None
    if (base - kb.index[-1]).days > 7 or (target - kt.index[-1]).days > 7:
        return None, None
    r = (pt.iloc[-1] / pb.iloc[-1] - 1) * 100
    k = (kt.iloc[-1] / kb.iloc[-1] - 1) * 100
    return float(r), float(r - k)


def add_returns(df, kospi, prices):
    for h in HORIZONS:
        vals = [fwd(c, pd.Timestamp(d), h, kospi, prices) for c, d in zip(df["종목코드"], df["기준일"])]
        df[f"r{h}"] = [v[0] for v in vals]
        df[f"x{h}"] = [v[1] for v in vals]
    return df


def stat(values):
    s = pd.Series(values, dtype="float64").dropna()
    if s.empty:
        return {"n": 0, "평균": None, "중앙값": None, "승률(+)%": None}
    return {"n": int(len(s)), "평균": round(float(s.mean()), 2), "중앙값": round(float(s.median()), 2),
            "승률(+)%": round(float((s > 0).mean() * 100), 1)}


def rank_ic(df, col):
    ics = []
    for _, g in df.groupby("기준일"):
        g = g.dropna(subset=[col])
        if len(g) >= 3:
            ics.append(float(g["순위"].rank().corr(g[col].rank())))  # 스피어만 = 순위끼리의 피어슨 (scipy 없음)
    arr = pd.Series(ics, dtype="float64")
    n = int(arr.count())
    if n < 2:
        return {"기준일수": n}
    t = arr.mean() / (arr.std(ddof=1) / np.sqrt(n))
    return {"기준일수": n, "IC 평균": round(float(arr.mean()), 3), "t값": round(float(t), 2),
            "IC 양수 비율%": round(float((arr > 0).mean() * 100), 1)}


def random_test(sur, k, dates, rng):
    """기준일마다 생존 종목에서 k개 무작위(비복원) 추출, 12개월 초과 평균. 실제 상위 k의 백분위."""
    pool, actual = {}, {}
    for d in dates:
        g = sur[sur["기준일"] == d].dropna(subset=["x12"])
        top = g[g["순위"] <= k]
        if len(g) < k or len(top) < k:
            continue
        pool[d] = g["x12"].to_numpy()
        actual[d] = float(top["x12"].mean())
    if not pool:
        return {"기준일수": 0}
    act_pooled = float(np.mean(list(actual.values())))
    draws = np.empty(REPS)
    per_date_pct, gaps, gap_med = [], [], []
    per_date_draws = {d: np.empty(REPS) for d in pool}
    for d, arr in pool.items():
        for r in range(REPS):
            per_date_draws[d][r] = rng.choice(arr, size=k, replace=False).mean()
        per_date_pct.append((per_date_draws[d] < actual[d]).mean() * 100)
        gaps.append(actual[d] - per_date_draws[d].mean())
        gap_med.append(actual[d] - float(np.median(per_date_draws[d])))
    for r in range(REPS):
        draws[r] = np.mean([per_date_draws[d][r] for d in pool])
    return {"기준일수": len(pool), "실제 평균 초과%": round(act_pooled, 2),
            "무작위 평균 초과%": round(float(draws.mean()), 2),
            "전체 백분위%": round(float((draws < act_pooled).mean() * 100), 1),
            "기준일별 백분위 평균%": round(float(np.mean(per_date_pct)), 1),
            "기준일별 백분위 중앙값%": round(float(np.median(per_date_pct)), 1),
            "기준일별 실제-무작위평균 격차 평균%p": round(float(np.mean(gaps)), 2),
            "기준일별 실제-무작위중앙값 격차 중앙값%p": round(float(np.median(gap_med)), 2),
            "기준일별 실제가 무작위 중앙값 이상인 날": int(sum(g >= 0 for g in gap_med))}


def analyze(label, days, picks, sur, keep_days):
    p = picks[picks["기준일"].isin(keep_days)]
    s = sur[sur["기준일"].isin(keep_days)]
    rng = np.random.default_rng(SEED)
    out = {"구간": label, "기준일(추천 있음)": int(p["기준일"].nunique()), "추천 행": int(len(p))}

    rank_rows = []
    for k in range(1, 11):
        g = p[p["순위"] == k]
        row = {"순위": k, "n": int(g["x12"].notna().sum())}
        for h in HORIZONS:
            st = stat(g[f"x{h}"])
            row.update({f"{h}m_n": st["n"], f"{h}m_초과평균": st["평균"], f"{h}m_초과중앙": st["중앙값"],
                        f"{h}m_승률%": st["승률(+)%"]})
        row["12m_수익평균"] = stat(g["r12"])["평균"]
        rank_rows.append(row)
    out["순위별"] = rank_rows

    groups = {"1~3": (1, 3), "4~6": (4, 6), "7~10": (7, 10)}
    grp = {}
    for name, (lo, hi) in groups.items():
        g = p[(p["순위"] >= lo) & (p["순위"] <= hi)]
        grp[name] = {f"{h}m": stat(g[f"x{h}"]) for h in HORIZONS}
        grp[name]["12m_수익"] = stat(g["r12"])
    out["묶음"] = grp
    out["1~3 minus 7~10 (12m 초과 평균, %p)"] = (
        round(grp["1~3"]["12m"]["평균"] - grp["7~10"]["12m"]["평균"], 2)
        if grp["1~3"]["12m"]["평균"] is not None and grp["7~10"]["12m"]["평균"] is not None else None)

    out["순위 IC(원수익)"] = {f"{h}m": rank_ic(p, f"r{h}") for h in HORIZONS}
    out["순위 IC(초과)"] = {f"{h}m": rank_ic(p, f"x{h}") for h in HORIZONS}

    # 생존 종목 비교 (기준일별 평균 후 평균)
    per_date = []
    for d in keep_days:
        g = s[s["기준일"] == d].dropna(subset=["x12"])
        if g.empty:
            continue
        top = g[g["순위"] <= 10]
        rest = g[g["순위"].isna()]
        per_date.append({"기준일": d, "생존 수": int((sur["기준일"] == d).sum()), "유효 생존": len(g),
                         "추천10 평균": top["x12"].mean() if len(top) else np.nan,
                         "탈락(추천 밖 생존) 평균": rest["x12"].mean() if len(rest) else np.nan,
                         "생존 전체 평균": g["x12"].mean()})
    pdf = pd.DataFrame(per_date)
    surv_count = {d: int((sur["기준일"] == d).sum()) for d in keep_days}
    counts = pd.Series(list(surv_count.values()))
    out["생존 수 분포"] = {"기준일수": int(len(counts)), "0개인 날": int((counts == 0).sum()),
                           "1~10개인 날": int(((counts >= 1) & (counts <= 10)).sum()),
                           "10개 초과인 날": int((counts > 10).sum()),
                           "10개 이하인 날 비율%": round(float((counts <= 10).mean() * 100), 1) if len(counts) else None,
                           "생존 수 중앙값(0 포함)": float(counts.median()) if len(counts) else None,
                           "최대": int(counts.max()) if len(counts) else None}
    if not pdf.empty:
        big = pdf[pdf["생존 수"] > 10]
        out["추천10 vs 생존 전체 (추천 있는 날, 12m 초과%)"] = {
            "기준일수": int(len(pdf)),
            "추천10 평균": round(float(pdf["추천10 평균"].mean()), 2),
            "생존 전체 평균": round(float(pdf["생존 전체 평균"].mean()), 2),
            "추천10 평균이 생존 전체보다 큰 날": int((pdf["추천10 평균"] > pdf["생존 전체 평균"]).sum())}
        out["생존 10 초과인 날: 추천10 vs 탈락 생존 (12m 초과%)"] = {
            "기준일수": int(len(big)),
            "추천10 평균": round(float(big["추천10 평균"].mean()), 2) if len(big) else None,
            "탈락 생존 평균": round(float(big["탈락(추천 밖 생존) 평균"].mean()), 2) if len(big) else None,
            "추천10이 더 큰 날": int((big["추천10 평균"] > big["탈락(추천 밖 생존) 평균"]).sum()) if len(big) else 0}
    else:
        out["추천10 vs 생존 전체 (추천 있는 날, 12m 초과%)"] = {"기준일수": 0}

    dates_pick = sorted(p["기준일"].unique())
    out["무작위 대조 상위3 (12m 초과%)"] = random_test(s, 3, dates_pick, rng)
    out["무작위 대조 상위10 (12m 초과%)"] = random_test(s, 10, dates_pick, rng)
    out["_pdf"] = pdf
    return out


def latest_books():
    latest = {}
    for path in BOOKS.glob("스마트머니_분석_*~*_실행*.xlsx"):
        m = re.search(r"(\d{8})~(\d{8})_실행", path.name)
        if not m:
            continue
        start, day = (datetime.strptime(x, "%Y%m%d") for x in m.groups())
        if not 80 <= (day - start).days <= 100:
            continue
        stamp = day.strftime("%Y-%m-%d")
        if stamp not in latest or path.stat().st_mtime > latest[stamp].stat().st_mtime:
            latest[stamp] = path
    return latest


def ordering_check(days, picks, surv):
    """v9 순서 규칙(PER 순위 + ROE 높은 순위 합, 동점은 PER 순위)으로 생존 종목을 다시 세워 CSV 순서와 비교.
    뒤로 보냄(영업이익 변동계수·기술/정책 업종)과 3년 추세 제외는 DART 자료라 재현하지 않음 — 가정으로 적음."""
    books = latest_books()
    rows = []
    for d in days:
        if d not in set(picks["기준일"]):
            continue
        csv_codes = picks[picks["기준일"] == d]["종목코드"].tolist()
        path = books.get(d)
        if path is None:
            rows.append({"기준일": d, "상태": "파일 없음", "추천 수": len(csv_codes)})
            continue
        fixed = pd.read_excel(path, sheet_name="고정 통과 전체", header=1, dtype={"종목코드": str})
        fixed["종목코드"] = fixed["종목코드"].str.zfill(6)
        fr = fixed[fixed["종목코드"].isin(surv.get(d, []))].copy()
        per = pd.to_numeric(fr["PER(배)"], errors="coerce")
        roe = pd.to_numeric(fr["ROE(%)"], errors="coerce")
        keep = per > 0
        fr, per, roe = fr[keep], per[keep], roe[keep]
        fr["_per"] = per.rank()
        fr["_sum"] = per.rank() + roe.rank(ascending=False)
        order = fr.sort_values(["_sum", "_per"], kind="mergesort")["종목코드"].tolist()
        pos = {c: i for i, c in enumerate(order)}
        seq = [pos.get(c) for c in csv_codes]
        missing = sum(v is None for v in seq)
        inv = sum(1 for a, b in zip(seq, seq[1:]) if a is not None and b is not None and a > b)
        top_same = set(c for c in csv_codes if c in pos) == set(order[:len(csv_codes)])
        rows.append({"기준일": d, "상태": "확인", "추천 수": len(csv_codes), "재계산 생존 수": len(order),
                     "CSV 순서 역전 쌍": inv, "재계산 위치 없음": missing,
                     "추천 집합 = 재계산 상위 집합": bool(top_same)})
    df = pd.DataFrame(rows)
    ok = df[df["상태"] == "확인"]
    summary = {"기준일 수": int(len(df)), "확인된 기준일": int(len(ok)),
               "역전 없는 기준일": int((ok["CSV 순서 역전 쌍"] == 0).sum()) if len(ok) else 0,
               "추천 집합 일치 기준일": int(ok["추천 집합 = 재계산 상위 집합"].sum()) if len(ok) else 0,
               "전체 역전 쌍": int(ok["CSV 순서 역전 쌍"].sum()) if len(ok) else 0}
    return df, summary


def main():
    days, picks, surv_map, kospi, prices = load()
    picks = add_returns(picks, kospi, prices)
    sur_rows = []
    for d, codes in surv_map.items():
        for c in codes:
            sur_rows.append({"기준일": d, "종목코드": c})
    sur = pd.DataFrame(sur_rows)
    sur = sur.merge(picks[["기준일", "종목코드", "순위"]], on=["기준일", "종목코드"], how="left")
    sur = add_returns(sur, kospi, prices)
    not_in = picks.merge(sur[["기준일", "종목코드"]].drop_duplicates(), on=["기준일", "종목코드"], how="left", indicator=True)
    not_in = not_in[not_in["_merge"] == "left_only"][["기준일", "종목코드", "순위"]]
    price_ok = {h: int(picks[f"r{h}"].notna().sum()) for h in HORIZONS}

    all_days = [d for d in days]
    after = [d for d in days if d >= "2021-04-01"]
    full = analyze("전체", days, picks, sur, all_days)
    late = analyze("2021-04 이후", days, picks, sur, after)

    ord_df, ord_sum = ordering_check(days, picks, surv_map)

    # 기준가 확인: 기준가(원) vs 기준일 종가
    base_check = []
    for _, r in picks.iterrows():
        s, _ = prices.get(r["종목코드"], (pd.Series(dtype=float), []))
        pb = s[s.index <= pd.Timestamp(r["기준일"])]
        base_check.append(abs(pb.iloc[-1] - r["기준가(원)"]) / r["기준가(원)"] < 0.01 if len(pb) else None)
    base_ok = sum(1 for v in base_check if v)
    base_na = sum(1 for v in base_check if v is None)

    pdf_full = full.pop("_pdf")
    late.pop("_pdf")
    rank_df = pd.DataFrame(full["순위별"])
    rank_df.to_csv(LOG / "019_순위별_표.csv", index=False, encoding="utf-8-sig")
    pdf_full.to_csv(LOG / "019_생존_비교_기준일별.csv", index=False, encoding="utf-8-sig")
    ord_df.to_csv(LOG / "019_순서_검증.csv", index=False, encoding="utf-8-sig")

    result = {
        "as_of": str(AS_OF.date()),
        "기준일 75개": len(days), "추천 537건 기준 행": len(picks), "추천 있는 기준일": int(picks["기준일"].nunique()),
        "추천 중 생존 목록에 없는 행": not_in.to_dict("records"),
        "12m 가격 있는 추천 수": price_ok,
        "기준가 vs 기준일 종가 1% 이내 일치": {"일치": base_ok, "판단 불가": base_na, "전체": len(base_check)},
        "순서 검증 요약": ord_sum,
        "전체": full, "2021-04 이후": late,
    }
    (LOG / "019_v9순위_결과.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    print(json.dumps({k: v for k, v in result.items() if k not in ("전체", "2021-04 이후")}, ensure_ascii=False, indent=2, default=str))
    for block in (full, late):
        print(f"== {block['구간']} ==")
        for key, value in block.items():
            if key == "순위별":
                print(pd.DataFrame(value).to_string(index=False))
            elif key != "구간":
                print(key, json.dumps(value, ensure_ascii=False, default=str))
    print(ord_df.to_string(index=False))


if __name__ == "__main__":
    main()
