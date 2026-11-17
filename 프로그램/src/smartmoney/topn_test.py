"""v9 상위 N개 보유·월별 교체 비교(보고용 시험)."""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd
import smartmoney.bear_score as bs
from smartmoney.bear_score import index_series, portfolio
from smartmoney import strategy as S
from smartmoney.strategy_backtest import available_days, picks_by_day, LINE_SELL
from smartmoney.final_test import PERIODS
from smartmoney.strategy_exit import sale_index

ROOT=Path(__file__).resolve().parents[2]

def holdings_stats(picks, days, indexes, cache, strategy):
    cal=indexes['코스피'].index
    allrows=[]; prev=set(); overlaps=[]; open_lots=[]
    for day,g in picks.groupby('기준일',sort=True):
        now=set(g['종목코드'].astype(str).str.zfill(6))
        if prev: overlaps.append(len(now & prev)/len(now) if now else 0)
        prev=now
    for label,(first,last) in PERIODS.items():
        bought=picks[(picks['기준일']>=first)&(picks['기준일']<=last)]
        starts={}
        for _,r in bought.iterrows():
            code=str(r['종목코드']).zfill(6); day=r['기준일']; start=pd.Timestamp(day)
            if code not in cache: cache[code]=bs._closes(code)
            closes,breaks=cache[code]
            if not closes or any(pd.Timestamp(b)>start for b in breaks): continue
            series=pd.Series({pd.Timestamp(d):c for d,c in closes}).sort_index().reindex(cal,method='ffill')
            entry=cal[cal>=start]
            if not len(entry): continue
            base=float(r['기준가(원)'])
            prices=series.loc[entry[0]:].values
            # sale_index compares absolute close prices; pass the absolute sell price,
            # not a sell-price/base ratio.
            exit_indexes=[]
            for i in (1,2):
                line=r.get(f'매도{i}')
                ix=sale_index(prices,base,float(line) if pd.notna(line) else None,strategy.청산 or {})
                exit_indexes.append(ix)
            ends=[cal.get_loc(entry[0])+ix if ix is not None else len(cal)-1 for ix in exit_indexes]
            final_exit=max(ends)
            still_open=any(ix is None for ix in exit_indexes)
            starts.setdefault(code,[]).append((cal.get_loc(entry[0]),final_exit,still_open))
            if still_open:
                open_lots.append((code,final_exit))
        periodcal=cal[(cal>=pd.Timestamp(first))&(cal<=pd.Timestamp('2026-09-30'))]
        counts=[]
        for d in periodcal:
            i=cal.get_loc(d)
            counts.append(sum(1 for code,lots in starts.items()
                              if any(a<=i<b or (still_open and a<=i<=b) for a,b,still_open in lots)))
        allrows.append(dict(구간=label[0],평균=round(sum(counts)/len(counts),1) if counts else 0,최대=max(counts,default=0),마지막=counts[-1] if counts else 0))
    final_i=len(cal)-1
    final_open_codes={code for code,end in open_lots if end>=final_i}
    return allrows,round(sum(overlaps)/len(overlaps)*100,1) if overlaps else None, final_open_codes, len(open_lots)

def rebalance(frame, days, indexes, cache, after_sale):
    """매 기준일 목표 비중으로 재조정. 매매비용은 편도 0.25% × 비중 변화."""
    calendar=indexes['코스피'].loc[bs.FIRST:].index
    nav=pd.Series(1.0,index=calendar); held={}; weights={}; turnover=0.0; obs=[]
    groups={d:g.sort_values('순위') for d,g in frame.groupby('기준일')}
    events={}
    for day in days:
        ix=calendar[calendar>=pd.Timestamp(day)]
        if len(ix): events[ix[0]]=day
    prev_prices={}; daily_counts=[]
    for dt in calendar:
        if dt in events:
            day=events[dt]; g=groups.get(day,frame.iloc[:0]); targets={}
            for r in g.itertuples():
                code=str(r.종목코드).zfill(6)
                if code not in cache: cache[code]=bs._closes(code)
                closes,breaks=cache[code]
                if not closes or any(pd.Timestamp(b)>pd.Timestamp(day) for b in breaks): continue
                series=pd.Series({pd.Timestamp(d):c for d,c in closes}).sort_index()
                targets[code]=series
            new={c:1/len(targets) for c in targets} if targets else {}
            # 회전율은 신규 매수 금액 기준(초기 투입도 포트폴리오 100% 매수로 계산).
            delta=sum(max(new.get(c,0)-weights.get(c,0),0) for c in set(new)|set(weights))
            turnover+=delta; nav.loc[dt:]*=(1-0.0025*delta)
            held,weights=targets,new; obs.append(len(held))
            daily_counts.append(len(held))
            prev_prices={c:float(s.reindex([dt],method='ffill').iloc[0]) for c,s in held.items()}
            continue
        dayret=0.0
        current={}
        for c,s in held.items():
            px=float(s.reindex([dt],method='ffill').iloc[0]); prev=prev_prices.get(c,px)
            current[c]=px
            if prev: dayret+=weights[c]*(px/prev-1)
        nav.loc[dt:]*=(1+dayret); prev_prices=current
        daily_counts.append(len(held))
    # drawdown and total return; equity before first contribution normalized to 1
    end=nav.dropna(); peak=end.cummax(); dd=(end/peak-1).min()*100
    return (end.iloc[-1]-1)*100, dd, (sum(daily_counts)/len(daily_counts) if daily_counts else 0), turnover

def main():
    days, skipped=available_days(); s=S.load('v9 가치'); picks=picks_by_day(s,days,use_cache=False)
    picks=picks.copy(); picks['종목코드']=picks['종목코드'].astype(str).str.zfill(6)
    picks['순위']=picks.groupby('기준일').cumcount()+1
    indexes={name:series.loc[series.index<=pd.Timestamp('2026-09-30')] for name,series in index_series().items()}; cache={}; out=[]
    holdrows, overlap, final_open_codes, final_open_lots=holdings_stats(picks,days,indexes,cache,s)
    hpath=ROOT/'기록'/'검증기록'/'오늘_실행로그'/'실제보유종목수_2026-11-17.csv'
    pd.DataFrame(holdrows).assign(연속추천겹침비율_pct=overlap).to_csv(hpath,index=False,encoding='utf-8-sig')
    print(f'9/30 매도선 미도달 매수 건={final_open_lots}, 서로 다른 보유 종목={len(final_open_codes)}: {sorted(final_open_codes)}',flush=True)
    for label,(first,last) in PERIODS.items():
        bs.FIRST,bs.LAST=first,'2026-09-30'
        sample=[d for d in days if first<=d<=last]
        part=picks[picks['기준일'].isin(sample)]
        market_result=portfolio(part.reset_index(drop=True),indexes,cache,method=LINE_SELL)
        m=market_result['시장']; out.append(dict(방식='같은 매수일 시장(지수)',N='-',매도뒤='-',구간=label[0],누적=m['누적 수익%(지금까지)'],낙폭=m['최대 낙폭%(지금까지)'],보유수='',회전율=''))
        # 매도 뒤 현금·지수 모두. topn portfolio는 기준일마다 같은 총액, 분할 매도선 비중 유지.
        for n in (1,3,5,10):
            selected=part[part['순위']<=n].reset_index(drop=True)
            n_hold,_,_,_=holdings_stats(selected,sample,indexes,cache,s)
            heldavg={r['구간']:r['평균'] for r in n_hold}
            for mode in ('현금','지수'):
                result=portfolio(selected,indexes,cache,method=LINE_SELL,weighted_lines=[(0.5,{(r.기준일,r.종목코드):getattr(r,'매도1') for r in selected.itertuples()}),(0.5,{(r.기준일,r.종목코드):getattr(r,'매도2') for r in selected.itertuples()})],exit_rules=s.청산 or None,after_sale=mode)
                p=result['포트폴리오']; out.append(dict(방식='L 쌓기',N=n,매도뒤=mode,구간=label[0],누적=p['누적 수익%(지금까지)'],낙폭=p['최대 낙폭%(2023년 말까지)'],보유수=heldavg.get(label[0],0),회전율=''))
            # R은 0종목 월 현금. 시행 가능한 일 단위 재조정 시뮬레이션
            bs.FIRST,bs.LAST=first,'2026-09-30'
            ret,dd,avg,to=rebalance(part[part['순위']<=n],sample,indexes,cache,'현금')
            out.append(dict(방식='R 교체',N=n,매도뒤='현금(0종목 월)',구간=label[0],누적=round(ret,1),낙폭=round(dd,1),보유수=round(avg,1),회전율=round(to/max(len(sample)/12,1),1)))
        print('완료',label,flush=True)
    df=pd.DataFrame(out)
    path=ROOT/'기록'/'검증기록'/'오늘_실행로그'/'보유종목수_N비교_2026-11-17.csv'; path.parent.mkdir(parents=True,exist_ok=True); df.to_csv(path,index=False,encoding='utf-8-sig')
    print(df.to_string(index=False)); print(path)
if __name__=='__main__': main()
