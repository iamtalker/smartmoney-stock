"""Among stocks that passed the fixed (value) gate each month-end, what did the ones that went on to
rise vs. fall look like on the day they were picked? 12-month return vs the same-market index."""
import glob
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, "src")
from smartmoney.analysis.price import BASE_URL, _get_json, _subtract_months
from smartmoney.analysis.tracking import _at_horizon, _closes, _day

RULES_SINCE = "20260926_183000"
files: dict[str, Path] = {}
for f in glob.glob("output/검증/기준일별/*.xlsx"):
    p = Path(f)
    m = re.search(r"~(\d{8})_실행(\d{8}_\d{6})", p.name)
    if not m or m.group(2) < RULES_SINCE:
        continue
    d = m.group(1)
    if d not in files or m.group(2) > re.search(r"_실행(\d{8}_\d{6})", files[d].name).group(1):
        files[d] = p

rows = []
for d, p in sorted(files.items()):
    try:
        fx = pd.read_excel(p, "고정 통과 전체", header=1, dtype={"종목코드": str})
        val = pd.read_excel(p, "가치평가 전체", header=1, dtype={"종목코드": str, "업종코드": str})[["종목코드", "업종코드"]]
    except Exception:
        continue
    if fx.empty:
        continue
    fx["종목코드"] = fx["종목코드"].str.zfill(6)
    val["종목코드"] = val["종목코드"].str.zfill(6)
    fx = fx.merge(val, on="종목코드", how="left")
    fx["기준일"] = datetime.strptime(d, "%Y%m%d").date()
    rows.append(fx)
data = pd.concat(rows, ignore_index=True)
# one month-end per month (drop the older 24~26th-day runs when a month-end exists)
data["월"] = data["기준일"].map(lambda x: f"{x:%Y%m}")
last_day = data.groupby("월")["기준일"].transform("max")
data = data[data["기준일"] == last_day].copy()

codes = sorted(set(data["종목코드"]))
with ThreadPoolExecutor(10) as ex:
    series = dict(zip(codes, ex.map(_closes, codes)))
idx = _get_json(f"{BASE_URL}/market_index_history.json").get("series", {})
index_rows = {n: sorted((_day(k), float(v)) for k, v in s.get("rows", []) if _day(k)) for n, s in idx.items()}
NAMES = {"코스피": "코스피", "코스닥": "코스닥", "KOSPI": "코스피", "KOSDAQ": "코스닥"}
today = max(c[-1][0] for c, _ in series.values() if c)


def index_ret(market, start, months):
    name = NAMES.get(str(market))
    rows_ = index_rows.get(name) or []
    end = _subtract_months(start, -months)
    if end > today:
        return None
    a = [v for w, v in rows_ if w <= start]
    b = [v for w, v in rows_ if w <= end]
    return (b[-1] / a[-1] - 1) * 100 if a and b else None


data["r12"] = [_at_horizon(*series[c], d, b, 12, today)[0] for c, d, b in zip(data["종목코드"], data["기준일"], data["현재종가(원)"])]
data["m12"] = [index_ret(m, d, 12) for m, d in zip(data["시장"], data["기준일"])]
data["x12"] = data["r12"] - data["m12"]
data = data[data["x12"].notna()].copy()

num = lambda c: pd.to_numeric(data[c], errors="coerce")  # noqa: E731
data["PBR"] = num("PBR(배)")
data["PER"] = num("PER(배)").where(lambda v: v > 0)
data["ROE 최근12개월"] = num("ROE(%)")
data["ROE 10년평균"] = num("10년 평균 ROE(%)")
data["저평가 여유"] = num("저평가 여유(%)")
data["현금 감정사"] = num("현금 감정사(%)")
data["이익 감정사"] = num("이익 감정사(%)")
data["순현금/시총(%)"] = num("순현금(억원)") * 1e8 / num("시가총액(원)") * 100
data["부채비율"] = num("부채비율(%)")
data["10년 영업이익률"] = num("10년 평균 영업이익률(%)")
data["영업이익 증가율"] = num("영업이익 증가율(%)")
data["최근/평균 오너어닝"] = num("오너어닝(최근 1년, 억원)") / num("오너어닝(10년 평균, 억원)")
data["시총(억)"] = num("시가총액(원)") / 1e8
data["거래대금(억)"] = num("20일 평균 거래대금(원)") / 1e8
data["1년 주가변동"] = num("1년 변동률(%)")
data["52주 고가 대비"] = num("52주 고가 대비(%)")
FEATURES = ["PBR", "PER", "ROE 최근12개월", "ROE 10년평균", "저평가 여유", "현금 감정사", "이익 감정사", "순현금/시총(%)",
            "부채비율", "10년 영업이익률", "영업이익 증가율", "최근/평균 오너어닝", "시총(억)", "거래대금(억)", "1년 주가변동", "52주 고가 대비"]

# regime = the market's own 12 months after the 기준일
data["국면"] = np.where(data["m12"] < 0, "하락장", "상승장")
q = data.groupby("기준일")["x12"].transform(lambda s: s.rank(pct=True))
data["결과"] = np.where(q >= 2 / 3, "상위1/3", np.where(q <= 1 / 3, "하위1/3", "중간"))

print("표본", len(data), "기준일", data["기준일"].nunique(), "종목", data["종목코드"].nunique(), data["기준일"].min(), "~", data["기준일"].max())
print(data.groupby("국면").agg(건수=("x12", "size"), 기준일=("기준일", "nunique"), 평균초과=("x12", "mean")).round(1).to_string())

pd.set_option("display.width", 250)
out = []
for f in FEATURES:
    rec = {"지표": f}
    for regime in ("전체", "상승장", "하락장"):
        sub = data if regime == "전체" else data[data["국면"] == regime]
        top = sub.loc[sub["결과"] == "상위1/3", f].median()
        bot = sub.loc[sub["결과"] == "하위1/3", f].median()
        rec[f"{regime} 상위"] = top
        rec[f"{regime} 하위"] = bot
        # rank correlation of feature with excess return, within each date, averaged (date-level)
        corr = sub.groupby("기준일").apply(lambda g: g[f].rank().corr(g["x12"].rank()) if g[f].notna().sum() >= 5 else np.nan)
        rec[f"{regime} 상관"] = corr.mean()
    out.append(rec)
res = pd.DataFrame(out)
print(res.round(2).to_string())

# industry: KSIC 2-digit, stock-level (each stock counted once: mean excess)
data["업종2"] = data["업종코드"].astype(str).str[:2]
stock = data.groupby(["종목코드", "종목명", "업종2"]).agg(초과=("x12", "mean"), 횟수=("x12", "size")).reset_index()
ind = stock.groupby("업종2").agg(종목수=("종목코드", "size"), 평균초과=("초과", "mean"), 중앙초과=("초과", "median")).sort_values("평균초과")
print(ind[ind["종목수"] >= 4].round(1).to_string())
print("종목 단위:", len(stock), "종목, 평균 초과", round(stock["초과"].mean(), 1))
print("상위 10 종목:", stock.nlargest(10, "초과")[["종목명", "초과", "횟수"]].round(1).to_string(index=False))
print("하위 10 종목:", stock.nsmallest(10, "초과")[["종목명", "초과", "횟수"]].round(1).to_string(index=False))
data.to_pickle(Path(sys.argv[0]).parent / "winners.pkl")
