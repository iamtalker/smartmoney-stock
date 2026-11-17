"""009 기준선 재현: 고정 추천·기준일과 2026-09-30 종가 상한을 사용한다."""
import copy
import json
from pathlib import Path
import pandas as pd
from smartmoney import strategy as S, strategy_backtest as bt
from smartmoney.bear_score import index_series
from smartmoney.analysis.tracking import _closes

ROOT=Path(__file__).resolve().parents[3]
LOG=ROOT/'기록'/'검증기록'/'오늘_실행로그'
AS_OF=pd.Timestamp('2026-09-30')

def fixed_inputs():
    days=json.loads((LOG/'009_기준선_기준일_75개.json').read_text(encoding='utf-8'))
    picks=pd.read_csv(LOG/'009_기준선_추천_537건.csv',dtype={'기준일':str,'종목코드':str},encoding='utf-8-sig')
    picks['종목코드']=picks['종목코드'].str.zfill(6)
    indexes={name:series.loc[series.index<=AS_OF] for name,series in index_series().items()}
    price_cache={}
    for code in sorted(picks['종목코드'].unique()):
        closes,breaks=_closes(code)
        price_cache[code]=([(day,close) for day,close in closes if pd.Timestamp(day)<=AS_OF],breaks)
    return days,picks,indexes,price_cache

def compact(table):
    rows=table[table['전략']=='v9 가치']
    return [{'구간':r['구간'].split()[0],'누적%':r['누적%'],'낙폭%':r['최대 낙폭%'],'추천':int(r['추천 건수']),'매수일':int(r['매수 기준일'])} for _,r in rows.iterrows()]

def main():
    days,picks,indexes,cache=fixed_inputs()
    strategy=S.load('v9 가치')
    outcomes={}
    for run in (1,2):
        for mode in ('현금','지수'):
            table,_=bt.score(strategy,picks,days,indexes,cache,after_sale=mode)
            outcomes[f'{run}_{mode}']=compact(table)
    one=copy.deepcopy(strategy); one.최대=1
    picks1=picks.groupby('기준일',sort=False,group_keys=False).head(1).copy()
    for run in (1,2):
        table,_=bt.score(one,picks1,days,indexes,cache,after_sale='현금')
        outcomes[f'{run}_1등만_현금']=compact(table)
    print(f"기준일={len(days)} | 유효 추천 기준일={picks['기준일'].nunique()} | 추천={len(picks)} | 1등만={len(picks1)} | 종목 자료={len(cache)} | 종가 상한={AS_OF.date()}")
    for key,value in outcomes.items():
        print(key, json.dumps(value,ensure_ascii=False))
    if outcomes['1_현금']!=outcomes['2_현금'] or outcomes['1_지수']!=outcomes['2_지수'] or outcomes['1_1등만_현금']!=outcomes['2_1등만_현금']:
        raise SystemExit('두 차례 결과 불일치')
    (LOG/'009_기준선_재현.json').write_text(json.dumps({'as_of':str(AS_OF.date()),'days':len(days),'recommendations':len(picks),'active_pick_days':int(picks['기준일'].nunique()),'top1_recommendations':len(picks1),'outcomes':outcomes},ensure_ascii=False,indent=2,default=str),encoding='utf-8')

if __name__=='__main__':
    main()
