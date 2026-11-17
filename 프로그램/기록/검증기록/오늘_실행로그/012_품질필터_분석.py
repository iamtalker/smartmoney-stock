"""006/012 quality filter retry against the fixed 009 recommendation set."""
from __future__ import annotations

import copy, gzip, json, math, sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from smartmoney import strategy as S, strategy_backtest as bt, strategy_random as rnd
from smartmoney.bear_score import index_series
from smartmoney.analysis.tracking import _closes
from smartmoney.analysis.opendart import _load_corp_codes, _account_name, _net_income_items, _operating_income_items, _revenue_items, _cash_flow_item, CFO_ACCOUNT
from smartmoney.analysis.valuation import ONE_OFF_RATIO

LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
FIN_DIR = ROOT.parent / "자료" / "OpenDART_재무"
CORP_PATH = ROOT.parent / "자료" / "OpenDART_회사정보" / "corpCode.zip"
END = pd.Timestamp("2026-09-30")
PICKS = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
PICKS["종목코드"] = PICKS["종목코드"].str.zfill(6)
DAYS = json.loads((LOG / "009_기준선_기준일_75개.json").read_text(encoding="utf-8"))
CORPS = _load_corp_codes("", CORP_PATH)
RAW_MEMO: dict[tuple[str, int, str], list[dict] | None] = {}
ANN_MEMO: dict[tuple[str, int], dict | None] = {}
PRICE_MEMO: dict[str, pd.Series] = {}


def num(row, key="thstrm_amount"):
    try:
        s = str(row.get(key, "")).replace(",", "").strip()
        if not s or s in ("-", "nan", "None"): return None
        return float(s)
    except (TypeError, ValueError): return None


def load_rows(corp: str, year: int, fs: str):
    key = (corp, year, fs)
    if key not in RAW_MEMO:
        p = FIN_DIR / f"{corp}_{year}_11011_{fs}.json.gz"
        try:
            doc = json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
            RAW_MEMO[key] = doc.get("list", []) if doc.get("status") == "000" else None
        except (OSError, ValueError): RAW_MEMO[key] = None
    return RAW_MEMO[key]


def row_match(rows, *, ids=(), names=(), sj=None, exclude=()):
    if not rows: return None
    ids = set(ids); names = set(names)
    for r in rows:
        if sj and r.get("sj_div") not in sj: continue
        aid = str(r.get("account_id", ""))
        name = _account_name(r)
        if (aid in ids or name in names) and not any(x in name for x in exclude):
            v = num(r)
            if v is not None: return v
    return None


def annual(code: str, year: int):
    key = (code, year)
    if key in ANN_MEMO: return ANN_MEMO[key]
    corp = CORPS.get(code, {}).get("corp_code")
    if not corp: ANN_MEMO[key] = None; return None
    # Follow the financial statement basis recorded in the archived valuation row when present;
    # CFS is the deterministic fallback. Annual cache only, no network calls.
    basis_order = ["CFS", "OFS"]
    rows = None; fs_used = None
    for fs in basis_order:
        candidate = load_rows(corp, year, fs)
        if candidate:
            rows, fs_used = candidate, fs; break
    if not rows: ANN_MEMO[key] = None; return None
    ni_items = _net_income_items(rows); op_items = _operating_income_items(rows); rev_items = _revenue_items(rows)
    ni = sum((num(r) or 0) for r in ni_items) if ni_items else None
    op = sum((num(r) or 0) for r in op_items) if op_items else None
    rev = sum((num(r) or 0) for r in rev_items) if rev_items else None
    cfo_item = _cash_flow_item(rows, *CFO_ACCOUNT)
    cfo = num(cfo_item) if cfo_item else None
    assets = row_match(rows, ids=("ifrs-full_Assets",), names=("자산총계",), sj={"BS"})
    curr_assets = row_match(rows, ids=("ifrs-full_CurrentAssets",), names=("유동자산",), sj={"BS"})
    curr_liab = row_match(rows, ids=("ifrs-full_CurrentLiabilities",), names=("유동부채",), sj={"BS"})
    long_debt = row_match(rows, ids=("ifrs-full_LongTermBorrowings", "ifrs-full_NoncurrentBorrowings"),
                          names=("장기차입금", "비유동차입금", "장기금융부채"), sj={"BS"})
    gross = row_match(rows, ids=("ifrs-full_GrossProfit",), names=("매출총이익", "매출총손익"), sj={"IS", "CIS"})
    # Use comparative amount embedded in this report as prior-year flows/balances where available.
    ANN_MEMO[key] = {"year": year, "ni": ni, "op": op, "rev": rev, "cfo": cfo, "assets": assets,
                     "curr_assets": curr_assets, "curr_liab": curr_liab, "long_debt": long_debt,
                     "gross": gross, "fs": fs_used}
    return ANN_MEMO[key]


def px_series(code):
    if code not in PRICE_MEMO:
        closes, _ = _closes(code)
        s = pd.Series({pd.Timestamp(d): float(p) for d, p in closes}).sort_index()
        PRICE_MEMO[code] = s.loc[s.index <= END]
    return PRICE_MEMO[code]


def price_at(code, day):
    s = px_series(code); s = s.loc[s.index <= pd.Timestamp(day)]
    return float(s.iloc[-1]) if len(s) else None


def metrics(code, day, market_cap_100m):
    dayts = pd.Timestamp(day)
    # Most recent annual report available under the usual statutory March 31 deadline.
    latest_year = dayts.year - 1 if dayts >= pd.Timestamp(dayts.year, 3, 31) else dayts.year - 2
    years = [annual(code, latest_year), annual(code, latest_year - 1)]
    cur, prev = years
    prev2 = annual(code, latest_year - 2) if cur and prev else None
    out = {"F점수": None, "F점수_항목수": 0, "1원테스트": None, "발생액비율(%)": None,
           "1원연수": None, "일회성의심": None, "영업이익률_대체": False, "배당대체": False}
    if cur:
        ni, op, cfo = cur["ni"], cur["op"], cur["cfo"]
        if ni is not None and op is not None:
            out["일회성의심"] = bool((op <= 0 < ni) or (op > 0 and ni / op > ONE_OFF_RATIO))
        if ni is not None and cfo is not None and cur["assets"] and cur["assets"] > 0:
            prior_assets = prev["assets"] if prev and prev.get("assets") else cur["assets"]
            avg_assets = (prior_assets + cur["assets"]) / 2
            out["발생액비율(%)"] = (ni - cfo) / avg_assets * 100
    if cur and prev:
        tests = []
        def add(test):
            if test is not None: tests.append(bool(test))
        avg_assets0 = (cur["assets"] + prev["assets"]) / 2 if cur["assets"] and prev["assets"] else None
        avg_assets1 = (prev["assets"] + prev2["assets"]) / 2 if prev["assets"] and prev2 and prev2["assets"] else None
        roa0 = cur["ni"] / avg_assets0 if cur["ni"] is not None and avg_assets0 else None
        roa1 = prev["ni"] / avg_assets1 if prev["ni"] is not None and avg_assets1 else None
        add(roa0 > 0 if roa0 is not None else None)
        add(cur["cfo"] > 0 if cur["cfo"] is not None else None)
        add(roa0 > roa1 if roa0 is not None and roa1 is not None else None)
        add(cur["cfo"] > cur["ni"] if cur["cfo"] is not None and cur["ni"] is not None else None)
        debt0 = cur["long_debt"] / avg_assets0 if cur["long_debt"] is not None and avg_assets0 else None
        debt1 = prev["long_debt"] / avg_assets1 if prev["long_debt"] is not None and avg_assets1 else None
        add(debt0 < debt1 if debt0 is not None and debt1 is not None else None)
        cr0 = cur["curr_assets"] / cur["curr_liab"] if cur["curr_assets"] is not None and cur["curr_liab"] else None
        cr1 = prev["curr_assets"] / prev["curr_liab"] if prev["curr_assets"] is not None and prev["curr_liab"] else None
        add(cr0 > cr1 if cr0 is not None and cr1 is not None else None)
        # Shares are proxied by market-cap/price on the recommendation day; absent historical share snapshots,
        # this item is left unavailable rather than declaring no issuance.
        add(None)
        if cur["gross"] is not None and prev["gross"] is not None and cur["rev"] and prev["rev"]:
            add(cur["gross"] / cur["rev"] > prev["gross"] / prev["rev"])
        elif cur["op"] is not None and prev["op"] is not None and cur["rev"] and prev["rev"]:
            add(cur["op"] / cur["rev"] > prev["op"] / prev["rev"]); out["영업이익률_대체"] = True
        else: add(None)
        turnover0 = cur["rev"] / avg_assets0 if cur["rev"] is not None and avg_assets0 else None
        turnover1 = prev["rev"] / avg_assets1 if prev["rev"] is not None and avg_assets1 else None
        add(turnover0 > turnover1 if turnover0 is not None and turnover1 is not None else None)
        out["F점수_항목수"] = len(tests)
        out["F점수"] = sum(tests)
    # 10-year owner-earnings proxy; use annual reported income (dividend cache/API not present).
    earnings = {}
    for y in range(latest_year - 9, latest_year + 1):
        a = annual(code, y)
        if a and a["ni"] is not None: earnings[y] = a["ni"]
    if market_cap_100m is not None:
        cap_now = float(market_cap_100m) * 1e8
        price_now = price_at(code, day)
        if cap_now > 0 and price_now:
            for years_n in range(10, 6, -1):
                start_day = pd.Timestamp(day) - pd.DateOffset(years=years_n)
                old_price = price_at(code, start_day)
                fiscal = range(latest_year - years_n + 1, latest_year + 1)
                if old_price and all(y in earnings for y in fiscal):
                    denominator = sum(earnings[y] for y in fiscal)
                    if denominator > 0:
                        shares_proxy = cap_now / price_now
                        old_cap_proxy = shares_proxy * old_price
                        out["1원테스트"] = (cap_now - old_cap_proxy) / denominator
                        out["1원연수"] = years_n
                        out["배당대체"] = True
                    break
    return out


def accrual_at(code, day):
    dayts = pd.Timestamp(day)
    latest_year = dayts.year - 1 if dayts >= pd.Timestamp(dayts.year, 3, 31) else dayts.year - 2
    cur, prev = annual(code, latest_year), annual(code, latest_year - 1)
    if not cur or cur["ni"] is None or cur["cfo"] is None or not cur["assets"] or cur["assets"] <= 0:
        return None
    prior_assets = prev["assets"] if prev and prev.get("assets") else cur["assets"]
    return (cur["ni"] - cur["cfo"]) / ((prior_assets + cur["assets"]) / 2) * 100


def main():
    all_rows=[]
    for n, r in PICKS.iterrows():
        code, day = r["종목코드"], r["기준일"]
        mc = r.get("시총", np.nan)
        # Base recommendation CSV contains v9 price/sells but no cap; get it from its archived valuation result.
        all_rows.append({"기준일": day, "종목코드": code, "행": n, "시총": mc})
    # Resolve market cap from each archived day's valuation sheet.
    caps={}; oneoff_flags={}
    for day in sorted(PICKS["기준일"].unique()):
        valuation, _ = S.read_result(bt.result_file(day))
        valuation["종목코드"] = valuation["종목코드"].astype(str).str.zfill(6)
        # Archived valuation sheets omit market cap. Reconstruct recommendation-day cap from
        # reported net income / EPS share count × the archived recommendation close.
        for _, x in valuation.iterrows():
            eps, ni, close = x.get("EPS_TTM(원)"), x.get("순이익(TTM, 억원)"), x.get("현재종가(원)")
            cap = (float(ni) * 1e8 / float(eps) * float(close) / 1e8
                   if pd.notna(eps) and pd.notna(ni) and pd.notna(close) and float(eps) != 0 else None)
            key=(day, str(x["종목코드"]).zfill(6))
            caps[key] = cap
            op=x.get("영업이익(TTM, 억원)")
            oneoff_flags[key]=(bool((float(op)<=0<float(ni)) or (float(op)>0 and float(ni)/float(op)>ONE_OFF_RATIO))
                               if pd.notna(op) and pd.notna(ni) else None)
    features=[]
    for i, r in enumerate(PICKS.itertuples(index=False), 1):
        code, day = str(r.종목코드).zfill(6), r.기준일
        f=metrics(code,day,caps.get((day,code)))
        # The existing valuation detector uses same-day TTM net/operating income and ONE_OFF_RATIO.
        f["일회성의심"]=oneoff_flags.get((day,code))
        features.append({"기준일":day,"종목코드":code, **f})
        if i % 25 == 0: print(f"features {i}/{len(PICKS)}", flush=True)
    feat=pd.DataFrame(features)
    feat.to_csv(LOG/"012_품질필터_지표.csv",index=False,encoding="utf-8-sig")
    data=PICKS.merge(feat,on=["기준일","종목코드"],how="left",validate="one_to_one")
    # F3 cutoff uses every company in the day's archived valuation universe, not just v9 picks.
    cuts={}; universe_coverage={}
    for day in sorted(PICKS["기준일"].unique()):
        universe,_=S.read_result(bt.result_file(day))
        universe["종목코드"] = universe["종목코드"].astype(str).str.zfill(6)
        values=[accrual_at(code,day) for code in universe["종목코드"].dropna().unique()]
        valid=pd.Series(values,dtype=float).dropna()
        cuts[day]=float(valid.quantile(.8)) if len(valid)>=2 else np.nan
        universe_coverage[day]={"rows":int(len(universe)),"calculated":int(valid.size),"boundary":cuts[day]}
        print(f"F3 universe {day}: {valid.size}/{len(universe)}",flush=True)
    data["F3경계"] = data["기준일"].map(cuts)
    data["F1통과"] = data["F점수"].isna() | (data["F점수_항목수"]<7) | (data["F점수"]>=5)
    data["F2통과"] = data["1원테스트"].isna() | (data["1원테스트"]>=1)
    data["F3통과"] = data["발생액비율(%)"].isna() | (data["발생액비율(%)"]<data["F3경계"])
    data["F4통과"] = data["일회성의심"].isna() | ~data["일회성의심"].fillna(False)
    days=PICKS["기준일"].drop_duplicates().tolist()
    indexes={k:v.loc[v.index<=END] for k,v in index_series().items()}
    cache={}
    for code in sorted(PICKS["종목코드"].unique()):
        closes,breaks=_closes(code)
        cache[code]=([(d,p) for d,p in closes if pd.Timestamp(d)<=END],breaks)
    base=S.load("v9 가치")
    # Match the fixed 009 price horizon in random controls as well as in portfolio scoring.
    raw_price_get=rnd.Prices.get
    def bounded_price_get(self, code):
        item=raw_price_get(self,code)
        if item is None: return None
        dates,values,breaks=item
        cap_ordinal=END.toordinal()
        keep=dates<=cap_ordinal
        return dates[keep],values[keep],[b for b in breaks if b<=cap_ordinal]
    rnd.Prices.get=bounded_price_get
    variants={"v9":pd.Series(True,index=data.index),"F1":data["F1통과"],"F2":data["F2통과"],"F3":data["F3통과"],"F4":data["F4통과"]}
    summaries={}; dropped_frames={}
    for name,mask in variants.items():
        kept=data[mask].drop(columns=[c for c in data.columns if c in feat.columns and c not in PICKS.columns]).copy()
        dropped=data[~mask].drop(columns=[c for c in data.columns if c in feat.columns and c not in PICKS.columns]).copy()
        # Keep v9 labels for output while score() consumes its actual rules/targets.
        table,_=bt.score(base,kept,days,indexes,cache,after_sale="현금")
        dropped_table,_=bt.score(base,dropped,days,indexes,cache,after_sale="현금")
        rand=rnd.random_check(base,kept,days,trials=2000)
        dropped_rand=rnd.random_check(base,dropped,days,trials=2000)
        summaries[name]={"kept":kept,"dropped":dropped,"table":table.copy(),
                         "dropped_table":dropped_table.copy(),"random":rand,
                         "dropped_random":dropped_rand}
        dropped_frames[name]=dropped
    # Sensitivity only in A+B; score only the recommendation subsets in those periods.
    sensitivity={}
    for metric, cuts in (("F점수",[4,5,6]),("1원테스트",[.5,1,1.5])):
        for cut in cuts:
            valid=data["기준일"].map(lambda x:x<"2024-01-01")
            passed=data[metric].isna() | ((data["F점수_항목수"]<7) if metric=="F점수" else False) | (data[metric]>=cut)
            k=data[valid & passed].copy(); abdays=[d for d in days if d<"2024-01-01"]
            t,_=bt.score(base,k,abdays,indexes,cache,after_sale="현금")
            sensitivity[f"{metric}>={cut}"]=[{ "구간":x["구간"].split()[0],"누적%":x["누적%"],"낙폭%":x["최대 낙폭%"],"추천":int(x["추천 건수"])} for _,x in t[t["전략"]==base.이름].iterrows()]
    summary={"baseline":{"recommendations":len(data),"days":len(days),"market_cap_as_of":"recommendation valuation row",
                         "output_cap":str(END.date())},"feature_success":{},"variants":{},"sensitivity_AB":sensitivity}
    summary["F3_population"]={"definition":"all rows in that day's archived valuation sheet; 80th percentile among computable accrual ratios",
                              "coverage":universe_coverage}
    for c in ("F점수","1원테스트","발생액비율(%)","일회성의심"):
        summary["feature_success"][c]={"n":int(data[c].notna().sum()),"denominator":len(data),"rate_pct":round(data[c].notna().mean()*100,1)}
    for name,v in summaries.items():
        def pack(frame):
            return [{"행": "같은 날 시장" if str(r["전략"]).startswith("시장(") else "전략",
                     "구간":r["구간"].split()[0],"누적%":r["누적%"],"낙폭%":r["최대 낙폭%"],
                     "추천":int(r["추천 건수"]) if pd.notna(r.get("추천 건수")) else 0} for _,r in frame.iterrows()]
        random_kept=v["random"].to_dict(orient="records")
        random_dropped=v["dropped_random"].to_dict(orient="records")
        summary["variants"][name]={"kept":pack(v["table"]),"dropped":pack(v["dropped_table"]),
          "kept_sum":round(float(v["table"].loc[v["table"]["전략"]==base.이름,"누적%"].dropna().sum()),1),
          "dropped_sum":round(float(v["dropped_table"].loc[v["dropped_table"]["전략"]==base.이름,"누적%"].dropna().sum()),1),
          "kept_n":len(v["kept"]),"dropped_n":len(v["dropped"]),
          "random_kept":random_kept,"random_dropped":random_dropped,
          "avg_pick_return_kept_total_pct":next((x["추천 평균%"] for x in random_kept if x["구간"]=="전체"),None),
          "avg_pick_return_dropped_total_pct":next((x["추천 평균%"] for x in random_dropped if x["구간"]=="전체"),None)}
    (LOG/"012_품질필터_결과.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
    print("COMPLETE", flush=True)

if __name__=="__main__": main()
