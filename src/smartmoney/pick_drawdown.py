"""추천한 종목이 추천 뒤 얼마나 빠졌나(2026-10-03) — 그룹의 모든 추천 건에 대해 추천가 대비 최저점·지금·12개월 뒤 수익률.
액면분할·합병이 추천 뒤에 있는 종목은 가격 단위가 달라 뺌. 기본 그룹은 'v4 가치 추천 (3개월)'(감점 넣기 전 v4 기록 = git `d610995`의 기록/추천기록.csv).
usage: PYTHONIOENCODING=utf-8 .venv/Scripts/python -W ignore src/smartmoney/pick_drawdown.py 기록/추천기록.csv
"""
import sys; sys.path.insert(0,"src")
import pandas as pd
from smartmoney.analysis import tracking as t
G="v4 가치 추천 (3개월)"
r=pd.read_csv(sys.argv[1],dtype={"종목코드":str,"기준일":str},encoding="utf-8-sig")
r=r[r["그룹"]==G]
cache={}; rows=[]
for day,code,name,base in zip(r["기준일"],r["종목코드"],r["종목명"],r["기준가(원)"]):
    if code not in cache: cache[code]=t._closes(code)
    c,b=cache[code]; s=t._day(day)
    if not c or not s or any(w>s for w in b):   # 액면분할·합병 있으면 제외
        rows.append((day,code,name,base,None,None,None)); continue
    later=[x for w,x in c if w>s]
    if not later: rows.append((day,code,name,base,None,None,None)); continue
    low=(min(later)/base-1)*100; now=(later[-1]/base-1)*100
    end=t._subtract_months(s,-12); y=t._last_close(c,end) if end<=c[-1][0] else None
    rows.append((day,code,name,base,low,now,(y/base-1)*100 if y else None))
d=pd.DataFrame(rows,columns=["기준일","코드","종목","기준가","최저점%","현재%","12개월%"])
ok=d.dropna(subset=["최저점%"])
print("추천 건수",len(d),"계산 가능",len(ok),"종목수",ok["코드"].nunique(),"기간",d["기준일"].min(),d["기준일"].max())
for th in (-30,-40,-50):
    x=ok[ok["최저점%"]<=th]; print(f"추천 뒤 한 번이라도 {th}% 이하: 건 {len(x)} ({len(x)/len(ok)*100:.0f}%) 종목 {x['코드'].nunique()}")
for th in (-30,):
    x=ok[ok["현재%"]<=th]; print(f"지금 {th}% 이하: 건 {len(x)} 종목 {x['코드'].nunique()}")
    x=ok[ok["12개월%"]<=th]; print(f"12개월 뒤 {th}% 이하: 건 {len(x)} 종목 {x['코드'].nunique()}")
g=ok[ok["최저점%"]<=-30].groupby(["코드","종목"]).agg(건=("기준일","count"),첫추천=("기준일","min"),최악최저점=("최저점%","min"),현재평균=("현재%","mean")).sort_values("최악최저점").round(1)
pd.set_option("display.width",200); pd.set_option("display.max_rows",200)
print(g.to_string())
