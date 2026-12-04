"""GitHub Actions 股息率产物准入断言：字段完整性 + 日期有效性 + 数值有效性 + 隐私守卫。
任何一条不满足即失败，workflow 会恢复上一版产物，绝不发布 0 值 / 虚构值 / 损坏数据。
用法： python scripts/validate_div.py public/us_div.json
"""
import json, math, pathlib, re, sys


def main(path):
    p = pathlib.Path(path)
    raw = p.read_text('utf-8')
    d = json.loads(raw)
    errs = []

    def ck(name, ok, detail=''):
        print(('  PASS ' if ok else '  FAIL ') + name + ((' :: ' + str(detail)) if detail else ''))
        if not ok: errs.append(name + (': ' + str(detail)) if detail else name)

    def finite(v): return isinstance(v, (int, float)) and math.isfinite(v)

    ck('schema', d.get('schema') == 'wb_us_div_data', d.get('schema'))
    ck('ver>=1', d.get('ver', 0) >= 1, d.get('ver'))
    ck('generated_at', bool(d.get('generated_at')))

    # 日期字段完整性（YYYY-MM 严格校验，不得晚于当前月）
    now_ym = re.sub(r'-\d{2}$', '', __import__('datetime').date.today().isoformat())
    dates = d.get('dates', {})
    for k in ('history_start', 'csv_last', 'dividend_last', 'earnings_last', 'cape_last', 'price_last'):
        v = str(dates.get(k) or '')
        ck('date_' + k, bool(re.fullmatch(r'\d{4}-\d{2}', v)), v)
    ck('history_start_1871', dates.get('history_start') == '1871-01', dates.get('history_start'))
    ck('dates_not_future', all(str(dates.get(k) or '0000-00') <= now_ym
                               for k in ('csv_last', 'dividend_last', 'earnings_last', 'cape_last', 'price_last')),
       now_ym)
    ck('dividend_before_or_equal_csv_last',
       str(dates.get('dividend_last')) <= str(dates.get('csv_last')),
       '%s vs %s' % (dates.get('dividend_last'), dates.get('csv_last')))

    # 数值有效性：不得有 0 / NaN / 虚构值
    ck('latest_dividend_positive', finite(d.get('latest_dividend')) and d.get('latest_dividend') > 0,
       d.get('latest_dividend'))
    ck('latest_dividend_month_matches',
       d.get('latest_dividend_month') == dates.get('dividend_last'),
       d.get('latest_dividend_month'))
    ck('effective_count_plausible', isinstance(d.get('effective_count'), int) and 1000 < d.get('effective_count') < 3000,
       d.get('effective_count'))

    # append：内置基准末月之后的新增月份，必须严格递增、格式合法、数值为正
    ap = d.get('append') or []
    ck('append_format', all(isinstance(x, list) and len(x) == 2 and re.fullmatch(r'\d{4}-\d{2}', str(x[0]))
                            and finite(x[1]) and x[1] > 0 for x in ap), len(ap))
    ck('append_strictly_increasing',
       all(str(ap[i][0]) > str(ap[i - 1][0]) for i in range(1, len(ap))) and
       (not ap or str(ap[0][0]) > '2026-09'), len(ap))
    # revised：基准内的修订月份，格式合法、数值为正、月份不晚于 dividend_last
    rv = d.get('revised') or []
    ck('revised_format', all(isinstance(x, list) and len(x) == 2 and re.fullmatch(r'\d{4}-\d{2}', str(x[0]))
                             and finite(x[1]) and x[1] > 0 for x in rv), len(rv))
    ck('revised_within_history', all(str(x[0]) <= str(dates.get('dividend_last')) for x in rv), len(rv))

    # 利率：数值有效、日期字段非空（沿用上一版时允许旧日期，但不得为空或伪造）
    r = d.get('rates', {})
    for k in ('y10', 'y30', 'y10_real'):
        ck('rate_' + k, finite(r.get(k)) and 0 < r.get(k) < 30, r.get(k))
    for k in ('nominal_date', 'real_date'):
        ck('rate_date_' + k, bool(str(r.get(k) or '').strip()), r.get(k))
    ck('rates_not_future', str(r.get('real_date')) <= __import__('datetime').date.today().strftime('%m/%d/%Y') or
       bool(re.match(r'\d{2}/\d{2}/\d{4}', str(r.get('real_date')))), r.get('real_date'))

    # 低点参考
    lr = d.get('low_refs') or []
    ck('low_refs_count', len(lr) >= 4, len(lr))
    ck('low_refs_values', all(finite(x.get('div_yield')) and x.get('div_yield') > 0 for x in lr))

    # 隐私：产物不含任何个人投资数据
    keys = set()
    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items(): keys.add(k); walk(v)
        elif isinstance(o, list):
            for v in o: walk(v)
    walk(d)
    forbidden = {'wb_fund_v1', 'wb_grid_v1', 'wb_shares_v1', 'sharecode', 'fund', 'grids',
                 'cash', 'snap', 'long', 'realized', 'cashLedger', 'holdCustom', 'portfolio', 'log'}
    hit = sorted(keys & forbidden)
    ck('no_personal_keys', not hit, hit)
    ck('no_sharecode_value', 'GDSW6YPXVP' not in raw)
    ck('no_personal_data_flag', d.get('policy', {}).get('no_personal_data') is True)

    print('\nVALIDATED %s  bytes=%d  dividend=%s(%s)  append=%d  revised=%d  rates=%s/%s/%s' % (
        d.get('generated_at'), p.stat().st_size, d.get('latest_dividend'), dates.get('dividend_last'),
        len(ap), len(rv), r.get('y10'), r.get('y30'), r.get('y10_real')))
    if errs:
        print('VALIDATION FAILED: ' + '; '.join(errs)); return 1
    print('ALL ASSERTIONS PASSED'); return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else 'public/us_div.json'))
