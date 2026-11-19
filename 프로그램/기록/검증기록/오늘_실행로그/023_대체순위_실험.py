"""023 preregistered ranking experiment; supported archive scores only."""
import json
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from smartmoney import bear_score
from smartmoney.portfolio_reinvest import index_hold
from smartmoney.analysis.tracking import _closes

ROOT = Path(__file__).resolve().parents[3]
LOG = Path(__file__).resolve().parent
BOOKS = ROOT / 'output' / '검증' / '기준일별'
AS_OF = pd.Timestamp('2026-09-30')
BUNDLES = [('2020-04~2021-12', '2020-04', '2021-12'), ('2022-01~2023-06', '2022-01', '2023-06'), ('2023-07~2024-12', '2023-07', '2024-12')]
MODES = ('A', 'earnings_yield', 'owner_earnings_yield', 'weighted_rank')
METRICS = ('CAGR%', 'MDD%', '평균 보유 종목 수', '현금 비중 평균%', '코스피 CAGR%', '코스피 MDD%')


def load():
    days = json.loads((LOG / '009_기준선_기준일_75개.json').read_text(encoding='utf-8'))
    picks = pd.read_csv(LOG / '009_기준선_추천_537건.csv', dtype={'기준일': str, '종목코드': str}, encoding='utf-8-sig')
    picks['종목코드'] = picks['종목코드'].str.zfill(6)
    indexes = {k: v.loc[v.index <= AS_OF] for k, v in bear_score.index_series().items()}
    cache = {}
    for code in sorted(picks['종목코드'].unique()):
        closes, breaks = _closes(code)
        cache[code] = ([(d, p) for d, p in closes if pd.Timestamp(d) <= AS_OF], breaks)
    survraw = json.loads((ROOT / 'output/전략검증/캐시/v9_filter_by_day.json').read_text(encoding='utf-8'))
    survivors = {d: set(str(c).zfill(6) for c in v) for d, v in survraw.items()}
    return days, picks, indexes, cache, survivors


def latest_books():
    latest = {}
    for path in BOOKS.glob('스마트머니_분석_*~*_실행*.xlsx'):
        match = re.search(r'(\d{8})~(\d{8})_실행', path.name)
        if not match:
            continue
        start, day = (datetime.strptime(x, '%Y%m%d') for x in match.groups())
        if not 80 <= (day - start).days <= 100:
            continue
        stamp = day.strftime('%Y-%m-%d')
        if stamp not in latest or path.stat().st_mtime > latest[stamp].stat().st_mtime:
            latest[stamp] = path
    return latest


def archived_scores(picks):
    books = latest_books()
    rows = []
    eligible = 0
    cap_columns = set()
    for day, group in picks.groupby('기준일', sort=False):
        path = books.get(day)
        if path is None:
            raise FileNotFoundError(f'{day}: saved as-of evaluation workbook absent')
        raw = pd.read_excel(path, sheet_name='가치평가 전체', header=1, dtype={'종목코드': str})
        raw['종목코드'] = raw['종목코드'].astype(str).str.zfill(6)
        raw = raw.drop_duplicates('종목코드').set_index('종목코드')
        cap_col = next((c for c in ('시가총액(억원)', '시총(억원)') if c in raw.columns), None)
        if cap_col:
            cap_columns.add(cap_col)
        for _, pick in group.iterrows():
            record = raw.loc[pick['종목코드']] if pick['종목코드'] in raw.index else pd.Series(dtype=object)

            def num(column):
                return pd.to_numeric(pd.Series([record.get(column)]), errors='coerce').iloc[0]

            per, roe = num('PER(배)'), num('ROE(%)')
            owner = num('오너어닝(5년 평균, 억원)')
            cap = num(cap_col) if cap_col else np.nan
            row = {
                '기준일': day, '종목코드': pick['종목코드'], '종목명': pick.get('종목명', ''),
                '기준가(원)': pick['기준가(원)'], '목표주가(원)': pick['목표주가(원)'],
                '매도1': pick['매도1'], '매도2': pick['매도2'],
                '_earnings_yield': 100 / per if pd.notna(per) and per > 0 else np.nan,
                '_earnings_tie_roe': roe,
                '_owner_yield': 100 * owner / cap if pd.notna(owner) and pd.notna(cap) and cap > 0 else np.nan,
                '_owner_tie_roe': roe, '_per': per, '_roe': roe, '_owner': owner, '_cap': cap,
            }
            eligible += 1
            rows.append(row)

    frame = pd.DataFrame(rows)
    # A exactly retains 009's input order within each date.
    frame['A_순위'] = frame.groupby('기준일', sort=False).cumcount() + 1
    for mode in ('earnings_yield', 'owner_earnings_yield'):
        score = f'_{mode}' if mode == 'earnings_yield' else '_owner_yield'
        tie = '_earnings_tie_roe' if mode == 'earnings_yield' else '_owner_tie_roe'
        frame[f'{mode}_순위'] = 0
        for _, indices in frame.groupby('기준일', sort=False).groups.items():
            ordered = frame.loc[indices].sort_values([score, tie], ascending=[False, False], na_position='last', kind='mergesort').index
            frame.loc[ordered, f'{mode}_순위'] = range(1, len(ordered) + 1)

    frame['weighted_rank_순위'] = 0
    for _, indices in frame.groupby('기준일', sort=False).groups.items():
        group = frame.loc[indices]
        roe_rank = group['_roe'].rank(method='average', ascending=False, na_option='bottom')
        per_rank = group['_per'].rank(method='average', ascending=True, na_option='bottom')
        composite = 2 * roe_rank + per_rank
        # Stable input order breaks equal composite ranks.
        order = composite.sort_values(kind='mergesort').index
        frame.loc[order, 'weighted_rank_순위'] = range(1, len(order) + 1)

    owner_valid = frame['_owner'].notna() & frame['_cap'].notna() & frame['_cap'].gt(0)
    ey_valid = frame['_earnings_yield'].notna()
    weighted_valid = frame['_roe'].notna() & frame['_per'].notna()
    supported_modes = ['A']
    if ey_valid.any():
        supported_modes.append('earnings_yield')
    if owner_valid.any():
        supported_modes.append('owner_earnings_yield')
    if weighted_valid.any():
        supported_modes.append('weighted_rank')
    cap_label = ', '.join(sorted(cap_columns)) if cap_columns else 'unavailable in saved valuation workbook'
    coverage = {
        'eligible': eligible,
        'annual_ROE_dispersion': {'supported': 0, 'coverage_pct': 0.0, 'tested_variant': False,
                                  'reason': 'Saved valuation workbook has current/5y/10y ROE summaries, not actual annual ROE observations.'},
        'gross_margin_dispersion': {'supported': 0, 'coverage_pct': 0.0, 'tested_variant': False,
                                    'reason': 'Saved valuation workbook has no gross-margin field or annual gross-profit/revenue series.'},
        'earnings_yield': {'supported': int(ey_valid.sum()), 'coverage_pct': round(100 * ey_valid.mean(), 2),
                           'definition': '100 / positive archived as-of PER; descending ROE tie-break.'},
        'owner_earnings_yield': {'supported': int(owner_valid.sum()), 'coverage_pct': round(100 * owner_valid.mean(), 2),
                                 'market_cap_columns': cap_label,
                                 'definition': 'archived 5y average owner earnings (억원) / archived market cap (억원); descending ROE tie-break.'},
        'weighted_rank': {'supported': int(weighted_valid.sum()), 'coverage_pct': round(100 * weighted_valid.mean(), 2),
                          'definition': '2 × descending ROE rank + ascending PER rank; missing inputs sort last.'},
    }
    if not cap_columns:
        point_cap_path = ROOT / 'output/전략검증/하락종목/추천건_초과수익.csv'
        point_caps = pd.read_csv(point_cap_path, dtype={'기준일': str, '종목코드': str}, encoding='utf-8-sig')
        point_caps['종목코드'] = point_caps['종목코드'].str.zfill(6)
        cap_map = point_caps.drop_duplicates(['기준일', '종목코드']).set_index(['기준일', '종목코드'])['추천일 시총(억원)']
        frame['_cap'] = [cap_map.get((r['기준일'], r['종목코드']), np.nan) for _, r in frame.iterrows()]
        frame['_owner_yield'] = 100 * frame['_owner'] / frame['_cap'].where(frame['_cap'] > 0)
        owner_valid = frame['_owner'].notna() & frame['_cap'].notna() & frame['_cap'].gt(0)
        coverage['owner_earnings_yield'] = {
            'supported': int(owner_valid.sum()), 'coverage_pct': round(100 * owner_valid.mean(), 2),
            'market_cap_columns': '추천일 시총(억원) from point-in-time 021/018 ancillary archive',
            'cap_archive_rows': int(point_caps['추천일 시총(억원)'].notna().sum()),
            'definition': 'archived 5y average owner earnings (억원) / point-in-time archived recommendation-date market cap (억원); descending ROE tie-break.'}
        if owner_valid.sum() == 0:
            coverage['owner_earnings_yield']['tested_variant'] = False
        else:
            coverage['owner_earnings_yield']['tested_variant'] = True
    else:
        coverage['owner_earnings_yield']['tested_variant'] = bool(owner_valid.any())
    coverage['earnings_yield']['tested_variant'] = bool(ey_valid.any())
    coverage['weighted_rank']['tested_variant'] = bool(weighted_valid.any())
    coverage['tested_variants'] = supported_modes
    return frame, coverage


def compare_baseline(table, ref):
    ref = ref[(ref['매도방식'] == 'A') & ref['N'].isin([3, 5])].copy()
    a = table[table['안'] == 'A']
    merged = ref.merge(a, on=['시작일', 'N', '방식'], suffixes=('_016', '_023'), validate='one_to_one')
    distinct = merged[['시작일', 'N', '방식']].drop_duplicates().shape[0]
    check = {'rows_016_filtered': len(ref), 'rows_matched': len(merged), 'distinct_matches': distinct, 'max_abs_difference': {}}
    failed = len(ref) != 228 or len(merged) != 228 or distinct != 228
    for column in METRICS:
        diff = (merged[f'{column}_016'] - merged[f'{column}_023']).abs()
        check['max_abs_difference'][column] = float(diff.max()) if diff.notna().any() else None
        if not ((diff < 0.005) | diff.isna()).all():
            failed = True
    check['result'] = 'FAIL' if failed else 'PASS'
    return check, failed


def run_cell(days, ranked, indexes, cache, survivors, start, n, installment, mode):
    picks = ranked.copy()
    picks['순위'] = picks['A_순위'] if mode == 'A' else picks[f'{mode}_순위']
    picks = picks.sort_values(['기준일', '순위'], ascending=True, kind='stable')
    stock = bear_score.portfolio_reinvest(days, picks, indexes, cache, start, n, installment,
                                          sell_mode='A', survivors=survivors)
    index = index_hold(days, indexes, start, installment)
    row = {'시작일': start, 'N': n, '방식': '적립식' if installment else '일시금', '안': mode,
           **{metric: stock[metric] for metric in METRICS[:4]},
           '코스피 CAGR%': index['CAGR%'], '코스피 MDD%': index['MDD%']}
    return stock, row


def preregister(coverage):
    prereg = {
        'timestamp_local': pd.Timestamp.now(tz='Asia/Seoul').isoformat(),
        'scope': 'Frozen 009 universe only; 537 picks; default A preserves original 009 input row order within each date.',
        'starts': 57, 'starts_since_2021_04': 45, 'N': [3, 5],
        'cells': ['N3 lump sum', 'N3 installment', 'N5 lump sum', 'N5 installment'],
        'variants': coverage['tested_variants'],
        'coverage': coverage,
        'excluded_unavailable': ['annual_ROE_dispersion', 'gross_margin_dispersion'],
        'fixed_gates': 'Each required cell: median CAGR >= A +1.0 percentage point; median MDD no more than 3.0 points worse than A and not below -30%; at least two of three fixed start cohorts have higher median CAGR than A. Also report same direction for starts on/after 2021-04-01.',
        'simulation': 'Same 009 picks/count, entry price, sell1/sell2 and costs; only within-date ordering changes. Missing score ranks last, rows retained. Reinvest proceeds with portfolio_reinvest sell_mode A. Only supported nonzero-coverage variants are counted as tested.',
        'match_A': 'Filter 016_재투자_시작점별.csv to 매도방식=A and then N in [3,5]; require 228 distinct one-to-one matches and the same six METRICS within 0.005.',
        'limits': 'Saved valuation workbook lacks actual annual ROE series and gross-margin dispersion inputs; these archive limits are disclosed and those hypotheses are not tested. Point-in-time market cap comes from the ancillary recommendation archive, available for 464/537 frozen picks. Use only archived values; no API/current backfill. This is frozen-pick ranking research, not a full strategy rerun.',
    }
    (LOG / '023_사전등록.json').write_text(json.dumps(prereg, ensure_ascii=False, indent=2), encoding='utf-8')
    report = '# 023 사전등록 (2026-11-19)\n\n' + json.dumps(prereg, ensure_ascii=False, indent=2) + '\n'
    (ROOT / 'toGpt/023_2026-11-19_대체순위_사전등록.md').write_text(report, encoding='utf-8')


def judge(table):
    verdicts = []
    for n in (3, 5):
        for way in ('일시금', '적립식'):
            group = table[(table.N == n) & (table.방식 == way)]
            a = group[group['안'] == 'A']
            for mode in [m for m in MODES[1:] if m in set(group['안'])]:
                candidate = group[group['안'] == mode]
                ac, cc = float(a['CAGR%'].median()), float(candidate['CAGR%'].median())
                am, cm = float(a['MDD%'].median()), float(candidate['MDD%'].median())
                cohorts = []
                for label, lo, hi in BUNDLES:
                    aa = a[a.시작일.str[:7].between(lo, hi)]
                    xx = candidate[candidate.시작일.str[:7].between(lo, hi)]
                    cohorts.append({'cohort': label, 'A_CAGR_median': round(float(aa['CAGR%'].median()), 2),
                                    'candidate_CAGR_median': round(float(xx['CAGR%'].median()), 2)})
                cagr_gate = cc - ac >= 1.0
                mdd_gate = cm - am >= -3.0 and cm >= -30.0
                cohort_gate = sum(x['candidate_CAGR_median'] > x['A_CAGR_median'] for x in cohorts) >= 2
                late_a = a[a.시작일 >= '2021-04-01']['CAGR%'].median()
                late_x = candidate[candidate.시작일 >= '2021-04-01']['CAGR%'].median()
                verdicts.append({'N': n, '방식': way, '안': mode, 'A_CAGR': round(ac, 2),
                                 'candidate_CAGR': round(cc, 2), 'delta_CAGR': round(cc-ac, 2),
                                 'A_MDD': round(am, 2), 'candidate_MDD': round(cm, 2),
                                 'CAGR_gate': bool(cagr_gate), 'MDD_gate': bool(mdd_gate),
                                 'cohort_gate': bool(cohort_gate), 'cohorts': cohorts,
                                 '45_start_same_direction': bool(late_x >= late_a),
                                 'cell_pass': bool(cagr_gate and mdd_gate and cohort_gate)})
    return verdicts


def main():
    days, picks, indexes, cache, survivors = load()
    starts = days[:57]
    assert len(days) == 75 and len(starts) == 57 and len(days[30:]) == 45
    ranked, coverage = archived_scores(picks)
    assert len(ranked) == 537 and ranked.groupby('기준일').size().equals(picks.groupby('기준일').size())
    preregister(coverage)
    modes = tuple(coverage['tested_variants'])
    ref = pd.read_csv(LOG / '016_재투자_시작점별.csv', dtype={'시작일': str, '방식': str}, encoding='utf-8-sig')

    rows = []
    for start in starts:
        for n in (3, 5):
            for installment in (False, True):
                for mode in modes:
                    _, row = run_cell(days, ranked, indexes, cache, survivors, start, n, installment, mode)
                    rows.append(row)
                print(f'완료 {start} N{n}', flush=True)
    table = pd.DataFrame(rows)
    check, failed = compare_baseline(table, ref)
    if failed:
        raise SystemExit(f'A match failure: {check}')

    verdicts = judge(table)
    payload = {'as_of': str(AS_OF.date()), 'frozen_input': '009 75 dates, 537 picks; 57 starts, 45 since 2021-04',
               'A_reproduction': check, 'coverage': coverage, 'results': verdicts,
               'complete_rows': len(table), 'expected_rows': 57 * 4 * len(modes),
               'rule': 'sell_mode A in all variants; unsupported zero-coverage hypotheses excluded.'}
    (LOG / '023_대체순위_결과.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    table.to_csv(LOG / '023_대체순위_시작점별.csv', index=False, encoding='utf-8-sig')
    ranked.to_csv(LOG / '023_대체순위_고정유니버스.csv', index=False, encoding='utf-8-sig')
    print(json.dumps({'A': check, 'coverage': coverage, 'rows': len(table), 'verdicts': verdicts}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
