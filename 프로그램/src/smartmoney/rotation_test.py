"""All-in top-v9 pick rotation to the fixed second sell line (2026-11-17)."""
from __future__ import annotations
import sys
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartmoney import strategy as S
from smartmoney.strategy_backtest import available_days, picks_by_day
from smartmoney.bear_score import index_series, _closes, HALF_COST

ROOT = Path(__file__).resolve().parents[2]
END = pd.Timestamp('2026-09-30')

def metrics(nav):
    nav = nav.dropna()
    if len(nav) < 2 or nav.iloc[0] <= 0: return None, None
    years=(nav.index[-1]-nav.index[0]).days/365.25
    cagr=(nav.iloc[-1]/nav.iloc[0])**(1/years)-1 if years else 0
    return round(cagr*100,1), round(((nav/nav.cummax())-1).min()*100,1)

def main():
    days, skipped=available_days(); days=[d for d in days if '2020-04' <= d[:7] <= '2024-12']
    strategy=S.load('v9 가치'); picks=picks_by_day(strategy,days)
    indexes={k:v.loc[:END] for k,v in index_series().items()}
    cal=indexes['코스피'].loc['2020-04-01':END].index
    prices={}; rows=[]; trades_all=[]
    grouped={d:g.sort_values('기준일',kind='stable') for d,g in picks.groupby('기준일')}
    starts=[d for d in days if '2020-04' <= d[:7] <= '2024-12']
    # Fetch each distinct code once and keep aligned daily close arrays for fast repeated starts.
    codes=set(picks['종목코드'].astype(str).str.zfill(6)) if len(picks) else set()
    for j,code in enumerate(sorted(codes),1):
        raw,breaks=_closes(code)
        prices[code]=(pd.Series(dict((pd.Timestamp(x),v) for x,v in raw)).sort_index(),breaks)
        if j%50==0: print(f'가격 {j}/{len(codes)}',flush=True)
    for start in starts:
        first=pd.Timestamp(start); initial=100.0
        # Candidate dates on/after start; a zero-pick month leaves current position untouched.
        schedule=[d for d in starts if d>=start]
        events=[]
        for d in schedule:
            g=grouped.get(d)
            if g is not None and len(g): events.append((pd.Timestamp(d),g.iloc[0]))
        if not events: continue
        # daily marked account; cash after sale optionally follows the selected stock's market index.
        def run(mode):
            cash=initial; units=0.; code=None; line=None; buyday=None; buyprice=None; idxname='코스피'; index_units=0.
            event_i=0; nav=[]; local_trades=[]
            for day in cal[cal>=first]:
                while event_i<len(events) and events[event_i][0] <= day:
                    ed,row=events[event_i]; event_i+=1
                    if code is None:
                        if index_units:
                            ix=indexes[idxname]; lvl=ix.asof(day); cash=index_units*lvl if pd.notna(lvl) else 0; index_units=0
                        code=str(row['종목코드']).zfill(6); idxname='코스닥' if str(row['시장'])=='KOSDAQ' else '코스피'
                        ser,_=prices[code]
                        bought=ser.asof(day)
                        if pd.isna(bought) or bought<=0: code=None; continue
                        cash*=1-HALF_COST/100; units=cash/bought; cash=0.; buyday=day; buyprice=bought
                        line=row.get('매도2'); line=float(line) if pd.notna(line) and float(line)>bought else None
                        if line is None: local_trades.append({'산 날':day.date(),'買':'기준가 이하/없음'})
                value=cash
                if code:
                    ser,_=prices[code]; px=ser.asof(day)
                    if pd.notna(px):
                        value=units*px
                        if line is not None and px>=line and day>buyday:
                            proceeds=value*(1-HALF_COST/100)
                            local_trades.append({'종목코드':code,'산 날':buyday.date(),'판 날':day.date(),'수익률%':round((proceeds/(buyprice/(1-HALF_COST/100)*units)-1)*100,1),'이유':'2차 매도가'})
                            cash=proceeds; units=0; code=None; line=None; value=cash
                            if mode=='지수':
                                ix=indexes[idxname]; lvl=ix.asof(day); index_units=cash/lvl if pd.notna(lvl) else 0; cash=0
                elif index_units:
                    ix=indexes[idxname]; lvl=ix.asof(day); value=index_units*lvl if pd.notna(lvl) else 0
                nav.append((day,value/initial))
            if code:
                ser,_=prices[code]; px=ser.asof(END)
                local_trades.append({'종목코드':code,'산 날':buyday.date(),'판 날':'미매도(끝까지 보유)','수익률%':round(((px/buyprice)*(1-HALF_COST/100)**2-1)*100,1) if pd.notna(px) else None,'이유':'끝까지 보유'})
            return pd.Series(dict(nav)).sort_index(),local_trades
        cashnav,trades=run('현금'); idxnav,_=run('지수')
        c,m=metrics(cashnav); ci,mi=metrics(idxnav)
        rows.append({'시작 기준일':start,'현금 CAGR%':c,'현금 MDD%':m,'지수 CAGR%':ci,'지수 MDD%':mi,'거래 횟수':sum(t.get('이유')=='2차 매도가' for t in trades),'평균 보유일':None,'최장 보유':None})
        if start==starts[0]: trades_all=trades
    # Save raw result; summaries are in report.
    out=ROOT/'기록'/'검증기록'/'오늘_실행로그'; out.mkdir(parents=True,exist_ok=True)
    pd.DataFrame(trades_all).to_csv(out/'1등회전_거래내역_2026-11-17.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(rows).to_csv(out/'1등회전_시작점별_2026-11-17.csv',index=False,encoding='utf-8-sig')
    print(pd.DataFrame(rows).describe().to_string())
    print(f'usable_days={len(days)} skipped={len(skipped)} starts={len(rows)} trades={len(trades_all)}')

if __name__=='__main__': main()

