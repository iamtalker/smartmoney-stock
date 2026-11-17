"""010 하락종목 마무리 분석. 고정 009 537건과 기존 가격/재무 캐시만 읽는다."""
from __future__ import annotations

import gzip, json, math, sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from smartmoney.bear_score import index_series
from smartmoney.analysis.tracking import _closes
from smartmoney.analysis.opendart import _basic_eps_items, _net_income_items, _operating_income_items, _flow_ttm, REPORT_NAMES
from smartmoney.analysis.valuation import ONE_OFF_RATIO, HOLDING_COMPANY
from smartmoney import strategy as S
from smartmoney.strategy_backtest import result_file

LOG = ROOT / "기록" / "검증기록" / "오늘_실행로그"
OUT = ROOT / "output" / "전략검증" / "하락종목"
PICKS = pd.read_csv(LOG / "009_기준선_추천_537건.csv", dtype={"기준일": str, "종목코드": str}, encoding="utf-8-sig")
PICKS["종목코드"] = PICKS["종목코드"].str.zfill(6)
IDX = index_series()
FIN_DIR = ROOT.parent / "자료" / "OpenDART_재무"
CORP_PATH = ROOT.parent / "자료" / "OpenDART_회사정보" / "corpCode.zip"
from smartmoney.analysis.opendart import _load_corp_codes
CORP_MAP = _load_corp_codes("", CORP_PATH)
EPS_MEMO = {}
FLOW_MEMO = {}
UNIVERSES = {}
REC_FEATS = {}


def index_close(market, when):
    series = IDX.get(market)
    if series is None or not len(series): return None, None
    when = pd.Timestamp(when)
    prev = series.loc[series.index <= when]
    return (float(prev.iloc[-1]), prev.index[-1]) if len(prev) else (None, None)


def equal_weight_market_12m(prices):
    """Same day-specific investable universe as 002, held equally for twelve months."""
    universes = UNIVERSES
    for day in sorted(PICKS["기준일"].unique()):
        valuation, supply = S.read_result(result_file(day))
        ctx = S.make_context(valuation, datetime.strptime(day, "%Y-%m-%d").date(), supply=supply)
        frame = ctx.base
        for rec in PICKS[PICKS["기준일"] == day].itertuples(index=False):
            code = str(rec[1]).zfill(6)
            found = frame[frame["종목코드"].astype(str).str.zfill(6) == code]
            if len(found): REC_FEATS[(day, code)] = found.iloc[0].to_dict()
        frame = frame[(frame["시총"] >= 1000) & (frame["거래대금20"] >= 5) & frame["현재가"].notna()]
        for market in frame["시장"].dropna().unique():
            universes[(day, market)] = [(str(r.종목코드).zfill(6), float(r.현재가)) for r in frame[frame["시장"] == market].itertuples()]
    codes = sorted({c for group in universes.values() for c, _ in group} - set(prices))
    def load(code):
        try: return code, _closes(code)
        except Exception: return code, ([], [])
    with ThreadPoolExecutor(max_workers=10) as pool:
        for code, pair in pool.map(load, codes):
            closes, breaks = pair
            prices[code] = (pd.Series({pd.Timestamp(d): float(p) for d, p in closes}).sort_index(), breaks)
    result = {}
    for (day, market), group in universes.items():
        start = pd.Timestamp(day); horizon = start + pd.Timedelta(days=365)
        returns = []
        for code, _base in group:
            series, breaks = prices[code]
            if any(pd.Timestamp(b) > start and pd.Timestamp(b) <= horizon for b in breaks): continue
            before = series.loc[series.index <= start]
            after = series.loc[series.index >= horizon]
            if not len(before) or not len(after): continue
            returns.append(float(after.iloc[0]) / float(before.iloc[-1]) - 1)
        result[(day, market)] = (float(np.mean(returns))*100 if returns else np.nan, len(returns), len(group))
    return result


def equal_weight_return(start, end, market, prices):
    group = UNIVERSES.get((pd.Timestamp(start).strftime("%Y-%m-%d"), market), [])
    returns=[]
    for code, _ in group:
        series, breaks=prices[code]
        if any(pd.Timestamp(b)>pd.Timestamp(start) and pd.Timestamp(b)<=pd.Timestamp(end) for b in breaks): continue
        before=series.loc[series.index<=pd.Timestamp(start)]
        after=series.loc[series.index<=pd.Timestamp(end)]
        if len(before) and len(after): returns.append(float(after.iloc[-1])/float(before.iloc[-1])-1)
    return float(np.mean(returns))*100 if returns else np.nan


def mann_whitney_p(a, b):
    """Two-sided asymptotic Mann–Whitney p-value with average ranks and tie correction."""
    a=pd.Series(a).dropna().astype(float); b=pd.Series(b).dropna().astype(float)
    n1,n2=len(a),len(b); n=n1+n2
    if not n1 or not n2: return np.nan
    joined=pd.concat([a,b],ignore_index=True)
    ranks=joined.rank(method="average").iloc[:n1]
    u=float(ranks.sum()-n1*(n1+1)/2); mean=n1*n2/2
    ties=joined.value_counts().to_numpy(dtype=float)
    tie_sum=float(((ties**3)-ties).sum())
    variance=n1*n2/12*((n+1)-tie_sum/(n*(n-1))) if n>1 else 0
    if variance<=0: return 1.0
    z=max(abs(u-mean)-0.5,0)/math.sqrt(variance)
    return math.erfc(z/math.sqrt(2))


def eps_at(code, when):
    """Conservative report-deadline proxy; TTM uses cached DART EPS and existing helper."""
    when = pd.Timestamp(when)
    memo_key = (code, when.strftime("%Y-%m-%d"))
    if memo_key in EPS_MEMO: return EPS_MEMO[memo_key]
    # A periodic report is treated as available at its statutory deadline, not an assumed early filing.
    choices = []
    for year in range(2011, when.year + 1):
        deadlines = [(pd.Timestamp(year, 5, 15), "11013"), (pd.Timestamp(year, 8, 14), "11012"),
                     (pd.Timestamp(year, 11, 14), "11014"), (pd.Timestamp(year + 1, 3, 31), "11011")]
        for deadline, rc in deadlines:
            if deadline <= when: choices.append((deadline, year, rc))
    if not choices: return None, ""
    deadline, year, rc = max(choices)
    try:
        # Corp mapping is in the cached official ZIP. No API key is needed to read it.
        corp = CORP_MAP.get(code, {}).get("corp_code")
        if not corp: return None, ""
        def load(y, r, fs):
            p = FIN_DIR / f"{corp}_{y}_{r}_{fs}.json.gz"
            if not p.exists(): raise FileNotFoundError
            d = json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
            if d.get("status") != "000": raise ValueError
            return d.get("list", [])
        annual = load(year if rc == "11011" else year - 1, "11011", "CFS")
        current = annual if rc == "11011" else load(year, rc, "CFS")
        statements = {"annual": annual, "current": current}
        prior_cache = {}
        def prior_rows():
            if "rows" not in prior_cache: prior_cache["rows"] = load(year - 1, rc, "CFS")
            return prior_cache["rows"]
        eps = _flow_ttm(statements, rc, _basic_eps_items, "기본 EPS", REPORT_NAMES, prior_rows)
        EPS_MEMO[memo_key] = (float(eps), f"{year}-{rc} CFS (기한 대리)")
        return EPS_MEMO[memo_key]
    except Exception:
        # Try separate statements for issuers without a consolidated report.
        try:
            corp = CORP_MAP.get(code, {}).get("corp_code")
            if not corp: return None, ""
            def load(y, r, fs):
                p = FIN_DIR / f"{corp}_{y}_{r}_{fs}.json.gz"
                d = json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
                if d.get("status") != "000": raise ValueError
                return d.get("list", [])
            ay = year if rc == "11011" else year - 1
            annual = load(ay, "11011", "OFS")
            current = annual if rc == "11011" else load(year, rc, "OFS")
            statements = {"annual": annual, "current": current}
            prior = lambda: load(year - 1, rc, "OFS")
            EPS_MEMO[memo_key] = (float(_flow_ttm(statements, rc, _basic_eps_items, "기본 EPS", REPORT_NAMES, prior)), f"{year}-{rc} OFS (기한 대리)")
            return EPS_MEMO[memo_key]
        except Exception:
            EPS_MEMO[memo_key] = (None, "")
            return EPS_MEMO[memo_key]


def net_op_at(code, when):
    key = (code, pd.Timestamp(when).strftime("%Y-%m-%d"))
    if key in FLOW_MEMO: return FLOW_MEMO[key]
    when = pd.Timestamp(when)
    choices=[]
    for year in range(2011, when.year+1):
        for deadline, rc in [(pd.Timestamp(year,5,15),"11013"),(pd.Timestamp(year,8,14),"11012"),(pd.Timestamp(year,11,14),"11014"),(pd.Timestamp(year+1,3,31),"11011")]:
            if deadline<=when: choices.append((deadline,year,rc))
    if not choices: FLOW_MEMO[key]=(None,None); return FLOW_MEMO[key]
    _,year,rc=max(choices)
    corp=CORP_MAP.get(code,{}).get("corp_code")
    if not corp: FLOW_MEMO[key]=(None,None); return FLOW_MEMO[key]
    ay=year if rc=="11011" else year-1
    for fs in ("CFS","OFS"):
        try:
            def load(y,r):
                p=FIN_DIR/f"{corp}_{y}_{r}_{fs}.json.gz"
                d=json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
                if d.get("status")!="000": raise ValueError
                return d.get("list",[])
            annual=load(ay,"11011")
            current=annual if rc=="11011" else load(year,rc)
            statements={"annual":annual,"current":current}
            prior=lambda:load(year-1,rc)
            ni=_flow_ttm(statements,rc,_net_income_items,"당기순이익",REPORT_NAMES,prior)
            op=_flow_ttm(statements,rc,_operating_income_items,"영업이익",REPORT_NAMES,prior)
            ratio=ni/op if op>0 else None
            FLOW_MEMO[key]=(float(ni),float(op),float(ratio) if ratio is not None else None)
            return FLOW_MEMO[key]
        except Exception: continue
    FLOW_MEMO[key]=(None,None,None)
    return FLOW_MEMO[key]


def main():
    prices = {}
    rows = []
    market_eq = equal_weight_market_12m(prices)
    for _, r in PICKS.iterrows():
        code, start = r["종목코드"], pd.Timestamp(r["기준일"])
        if code not in prices:
            closes, breaks = _closes(code)
            prices[code] = (pd.Series({pd.Timestamp(d): float(p) for d, p in closes}).sort_index(), breaks)
        series, breaks = prices[code]
        later = series.loc[series.index > start]
        horizon = start + pd.Timedelta(days=365)
        after12 = series.loc[series.index >= horizon]
        if not len(after12): continue
        end_day, p12 = after12.index[0], float(after12.iloc[0])
        base, market = float(r["기준가(원)" ]), r["시장"]
        mret, market_n, market_all = market_eq.get((start.strftime("%Y-%m-%d"), market), (np.nan, 0, 0))
        ret = (p12 / base - 1) * 100
        trough_day = later.idxmin() if len(later) else start
        trough_price = float(later.min()) if len(later) else base
        last_day = series.index[-1] if len(series) else start
        last_price = float(series.iloc[-1]) if len(series) else base
        target = r.get("매도1", np.nan)
        hit = bool(pd.notna(target) and len(later) and (later >= float(target)).any())
        split = any(pd.Timestamp(b) > start for b in breaks)
        feat = REC_FEATS.get((start.strftime("%Y-%m-%d"), code), {})
        cap, netcash = feat.get("시총",np.nan), feat.get("순현금",np.nan)
        industry = str(feat.get("업종코드", ""))
        rows.append({"기준일": start.strftime("%Y-%m-%d"), "종목코드": code, "종목명": r["종목명"], "시장": market,
                     "기준가": base, "12개월일": end_day.strftime("%Y-%m-%d"), "12개월 수익률%": ret,
                     "동일가중 시장 수익률%": mret, "시장 표본수": market_n, "시장 모집단수": market_all,
                     "12개월 초과수익%": ret-mret if pd.notna(mret) else np.nan,
                     "바닥일": trough_day.strftime("%Y-%m-%d"), "바닥 수익률%": (trough_price/base-1)*100,
                     "현재 자료일": last_day.strftime("%Y-%m-%d"), "현재 수익률%": (last_price/base-1)*100,
                     "기준가 회복": last_price >= base, "1차 매도 도달": hit, "분할 등 단절": split,
                     "추천일 PER":feat.get("PER",np.nan),"추천일 PBR":feat.get("PBR",np.nan),"추천일 시총(억원)":cap,
                     "추천일 log10시총":math.log10(cap) if pd.notna(cap) and cap>0 else np.nan,
                     "추천일 순현금/시총%":netcash/cap*100 if pd.notna(netcash) and pd.notna(cap) and cap>0 else np.nan,
                     "추천일 지주회사":int(industry.startswith(HOLDING_COMPANY)) if industry else np.nan,
                     "시장(코스닥=1)":int(market=="코스닥"),
                     "매도1": target})
    df = pd.DataFrame(rows)
    # Threshold quantiles, stable unique recommendation-level ranking.
    valid_excess = df["12개월 초과수익%"].dropna()
    lo, hi = valid_excess.quantile([.25, .75]) if len(valid_excess) else (np.nan, np.nan)
    df["분위"] = np.where(df["12개월 초과수익%"] <= lo, "패자", np.where(df["12개월 초과수익%"] >= hi, "승자", "중간"))
    df["구간"] = pd.to_datetime(df["기준일"]).dt.year.map(lambda y: "C" if y >= 2024 else "A+B")
    candidates = ["추천일 순현금/시총%","추천일 지주회사","추천일 PBR","추천일 log10시총","시장(코스닥=1)"]
    ab = df[(df["구간"]=="A+B") & df["분위"].isin(["승자","패자"])]
    comparisons=[]
    for metric in candidates:
        winner=ab.loc[ab["분위"]=="승자",metric].dropna(); loser=ab.loc[ab["분위"]=="패자",metric].dropna()
        if len(winner)<5 or len(loser)<5: continue
        q75,q25=pd.concat([winner,loser]).quantile([.75,.25]); scale=float(q75-q25)
        delta=float(winner.median()-loser.median())
        pvalue=mann_whitney_p(winner,loser)
        comparisons.append({"지표":metric,"A+B 승자 중앙값":float(winner.median()),"A+B 패자 중앙값":float(loser.median()),
                            "중앙값 차이(승자-패자)":delta,"A+B 맨-휘트니 p":pvalue,
                            "표준화 차이":abs(delta)/scale if scale else 0.0})
    comparison=pd.DataFrame(comparisons).sort_values("표준화 차이",ascending=False) if comparisons else pd.DataFrame()
    if len(comparison):
        comparison.head(2).to_csv(OUT/"A_B_선택지표.csv",index=False,encoding="utf-8-sig")
        validations=[]
        for _,pick in comparison.head(2).iterrows():
            metric=pick["지표"]; c=df[(df["구간"]=="C") & df[metric].notna()]
            win_m=float(pick["A+B 승자 중앙값"]); lose_m=float(pick["A+B 패자 중앙값"])
            threshold=(win_m+lose_m)/2
            signal=c[metric]>=threshold if win_m>=lose_m else c[metric]<=threshold
            high=c.loc[signal,"12개월 초과수익%"].dropna(); low=c.loc[~signal,"12개월 초과수익%"].dropna()
            pvalue=mann_whitney_p(high,low) if len(high) and len(low) else np.nan
            validations.append({"지표":metric,"방향":"승자 중앙값 쪽","분할 기준":threshold,"C 신호군 n":len(high),
                                "C 반대군 n":len(low),"C 신호군 초과수익 중앙값":float(high.median()) if len(high) else np.nan,
                                "C 반대군 초과수익 중앙값":float(low.median()) if len(low) else np.nan,
                                "중앙값 차이":float(high.median()-low.median()) if len(high) and len(low) else np.nan,
                                "C 맨-휘트니 p":pvalue,"판정":"확인" if len(high)>=10 and len(low)>=10 and high.median()>low.median() and pvalue<.05 else "불통과"})
        pd.DataFrame(validations).to_csv(OUT/"C_선택지표_검증.csv",index=False,encoding="utf-8-sig")
    else:
        comparison.to_csv(OUT/"A_B_선택지표.csv",index=False,encoding="utf-8-sig")
        pd.DataFrame().to_csv(OUT/"C_선택지표_검증.csv",index=False,encoding="utf-8-sig")
    df.to_csv(OUT / "추천건_초과수익.csv", index=False, encoding="utf-8-sig")
    stock = df.groupby(["종목코드", "종목명"], as_index=False).agg(추천건수=("12개월 초과수익%", "size"), 평균초과수익=("12개월 초과수익%", "mean"))
    stock.to_csv(OUT / "종목별_평균초과수익.csv", index=False, encoding="utf-8-sig")
    # Crash events from the full available history, one row per recommendation then deduped later.
    crash = []
    for _, r in PICKS.iterrows():
        code, start, base = r["종목코드"], pd.Timestamp(r["기준일"]), float(r["기준가(원)"])
        series, breaks = prices[code]
        later = series.loc[series.index > start]
        if not len(later) or (later.min()/base-1)*100 > -30: continue
        lowday, low = later.idxmin(), float(later.min())
        last = float(series.iloc[-1])
        mret=equal_weight_return(start,lowday,r["시장"],prices)
        eps0, basis0=eps_at(code,start); eps1,basis1=eps_at(code,lowday)
        eps_change=(eps1/eps0-1)*100 if eps0 and eps1 and eps0*eps1>0 else np.nan
        per0=base/eps0 if eps0 and eps0>0 else np.nan
        per1=low/eps1 if eps1 and eps1>0 else np.nan
        per_change=(per1/per0-1)*100 if pd.notna(per0) and pd.notna(per1) and per0>0 else np.nan
        ni0,op0,oneoff=net_op_at(code,start)
        feat=REC_FEATS.get((start.strftime("%Y-%m-%d"),code),{})
        cap,netcash=feat.get("시총",np.nan),feat.get("순현금",np.nan)
        industry=str(feat.get("업종코드", ""))
        target=r.get("매도1",np.nan)
        hit=bool(pd.notna(target) and (later>=float(target)).any())
        split=any(pd.Timestamp(b)>start and pd.Timestamp(b)<=lowday for b in breaks)
        if split: cause="자료 오류(분할 등 단절)"
        elif pd.notna(eps_change) and eps_change<=-30: cause="이익 악화"
        elif oneoff is not None and oneoff>ONE_OFF_RATIO: cause="일회성 이익"
        elif pd.notna(mret) and ((low/base-1)*100-mret)>=-10: cause="시장 동반 하락"
        elif pd.notna(per_change) and per0>0 and per1>0 and eps0>0 and eps1>0 and low<base and math.log(per1/per0) <= math.log(low/base)*.5: cause="평가 하락"
        else: cause="분류 유보(자료 부족/기타)"
        crash.append({"기준일":start.strftime("%Y-%m-%d"),"종목코드":code,"종목명":r["종목명"],"시장":r["시장"],
                      "기준가":base,"바닥일":lowday.strftime("%Y-%m-%d"),"바닥 수익률%":(low/base-1)*100,
                      "현재 자료일":series.index[-1].strftime("%Y-%m-%d"),"현재 수익률%":(last/base-1)*100,
                      "현재 회복":last>=base,"회복 소요일":int((series.loc[series.index>start][series.loc[series.index>start]>=base].index[0]-start).days) if len(series.loc[series.index>start][series.loc[series.index>start]>=base]) else np.nan,
                      "1차 매도 도달":hit,"EPS 추천일":eps0,"EPS 바닥일":eps1,"EPS 변화%":eps_change,"PER 추천일":per0,"PER 바닥일":per1,"PER 변화%":per_change,
                      "EPS자료 추천일":basis0,"EPS자료 바닥일":basis1,"시장 수익률%":mret,"추천일 순이익(TTM)":ni0,"추천일 영업이익(TTM)":op0,"순이익/영업이익 비율":oneoff,
                      "추천일 PBR":feat.get("PBR",np.nan),"추천일 시총(억원)":cap,
                      "추천일 순현금/시총%":netcash/cap*100 if pd.notna(netcash) and pd.notna(cap) and cap>0 else np.nan,
                      "추천일 지주회사":int(industry.startswith(HOLDING_COMPANY)) if industry else np.nan,"분류":cause})
    cr = pd.DataFrame(crash)
    cr.to_csv(OUT / "하락30_추천건.csv", index=False, encoding="utf-8-sig")
    # Same stock can occur repeatedly; company-level summary uses worst drawdown row as the event.
    if len(cr):
        stock_cr = cr.sort_values("바닥 수익률%").drop_duplicates("종목코드")
        stock_cr.to_csv(OUT / "하락30_종목별.csv", index=False, encoding="utf-8-sig")
    # Summary file is intentionally plain text for audit.
    summary=[]
    summary.append(f"009 모집단 537건; 만기된 12개월 결과 {len(df)}; 12개월 초과수익 상·하위 분위 경계 {lo:.2f}% / {hi:.2f}%")
    summary.append(f"12개월 초과수익 유효 {len(valid_excess)}; 승자 {int((df['분위']=='승자').sum())}, 패자 {int((df['분위']=='패자').sum())}; 종목별 묶음 {len(stock)}개")
    summary.append(f"가격 이력 마지막 날 {max((p[0].index[-1] for p in prices.values() if len(p[0])), default=pd.Timestamp('NaT'))}")
    summary.append(f"−30% 하락 추천건 {len(cr)} / 고유 종목 {cr['종목코드'].nunique() if len(cr) else 0}")
    summary.append("\n승자/패자 요약 (12개월 초과수익 기준):")
    summary.append(df.groupby("분위").agg(건수=("12개월 초과수익%","size"),초과수익중앙값=("12개월 초과수익%","median"),
                        종목수익중앙값=("12개월 수익률%","median"),시장수익중앙값=("동일가중 시장 수익률%","median")).to_string())
    summary.append("\n구간별 초과수익 분포:")
    summary.append(df.groupby("구간").agg(건수=("12개월 초과수익%","size"),중앙값=("12개월 초과수익%","median"),평균=("12개월 초과수익%","mean")).to_string())
    if len(cr):
        summary.append("\n−30% 하락 고유 종목(각 종목 최악 추천건 기준):")
        summary.append(stock_cr.groupby("분류").agg(종목수=("종목코드","size"),회복비율=("현재 회복","mean"),
                            매도도달비율=("1차 매도 도달","mean"),EPS표본=("EPS 변화%","count"),
                            EPS변화중앙값=("EPS 변화%","median"),PER변화중앙값=("PER 변화%","median")).to_string())
        summary.append(f"하락 종목 지표 결측: EPS {int(stock_cr['EPS 변화%'].isna().sum())}, PER {int(stock_cr['PER 변화%'].isna().sum())}, 시장 {int(stock_cr['시장 수익률%'].isna().sum())}, 일회성 비율 {int(stock_cr['순이익/영업이익 비율'].isna().sum())}")
        summary.append("\n초과수익 하위 10건:")
        summary.append(df.nsmallest(10,"12개월 초과수익%")[['기준일','종목명','12개월 수익률%','동일가중 시장 수익률%','12개월 초과수익%']].to_string(index=False))
    summary.append("\nOpenDART 지표 API: 키 로드 결과 빈 값 — 미호출. 2026-11-18 이 실행은 재무 캐시만 사용.")
    summary.append("맨-휘트니 p값은 동률 보정 정규근사(연속성 보정)로 계산; scipy는 설치돼 있지 않음.")
    if len(comparison):
        summary.append("\nA+B 사용 가능 대리지표 비교(표준화 차이 상위 2개 선택):")
        summary.append(comparison.head(2).to_string(index=False))
        summary.append("C 확인:")
        summary.append(pd.read_csv(OUT/"C_선택지표_검증.csv",encoding="utf-8-sig").to_string(index=False))
    (LOG/'010_가격_eps_요약.txt').write_text("\n".join(summary),encoding='utf-8')
    print("\n".join(summary))

if __name__ == '__main__': main()
