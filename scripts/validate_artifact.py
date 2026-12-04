"""GitHub Actions 产物准入断言：口径一致性 + 数据有效性 + 隐私守卫。

把用户 2026-12-01 的 6 项重点检查固化为 CI 硬断言，任何一条不满足即失败，
失败时 workflow 会恢复上一版产物，绝不发布 0 值 / 虚构值 / 混口径数据。
"""
import json, math, pathlib, sys


def pctl(vals, x):
    return sum(1 for v in vals if v < x) / len(vals) * 100


def main(path):
    p = pathlib.Path(path)
    raw = p.read_text('utf-8')
    d = json.loads(raw)
    errs = []

    def ck(name, ok, detail=''):
        print(('  PASS ' if ok else '  FAIL ') + name + ((' :: ' + str(detail)) if detail else ''))
        if not ok: errs.append(name + (': ' + str(detail)) if detail else name)

    ck('schema', d.get('schema') == 'wb_us_market_data', d.get('schema'))
    ck('ver>=2', d.get('ver', 0) >= 2, d.get('ver'))
    c, r, s, sg = d.get('cape', {}), d.get('rates', {}), d.get('stats', {}).get('1990年以来', {}), d.get('sigma', {})
    ck('generated_at', bool(d.get('generated_at')))

    daily, official = c.get('daily_estimate'), c.get('official_value')
    ck('official_cape_positive', isinstance(official, (int, float)) and 0 < official < 200, official)
    ck('daily_cape_positive', isinstance(daily, (int, float)) and 0 < daily < 200, daily)
    ck('current_equals_daily_estimate', c.get('current') == daily and c.get('current_is') == 'daily_estimate')
    ck('official_vs_daily_separated', c.get('official_month') and abs(official - daily) > 0.01,
       'official=%s(%s) daily=%s' % (official, c.get('official_month'), daily))

    # 用户重点 1：超额席勒收益率必须用自算日度估算 CAPE。
    # 动态校验（2026-12-04 修订）：只验「公式一致性 + 数值有效性 + 合理区间 + 日期有效性」，
    # 不再断言固定快照值（旧 -0.158 断言会把利率/价格正常变动后的新数据误判为失败）。
    sey = r.get('shiller_earnings_yield')
    ck('shiller_ey_from_daily', abs(sey - round(100 / daily, 4)) < 1e-6, '%s vs %s' % (sey, round(100 / daily, 4)))
    excess = r.get('excess_shiller_yield_pp')
    ck('excess_from_daily_minus_real', abs(excess - round(100 / daily - r.get('y10_real'), 4)) < 1e-6,
       '%s vs %s' % (excess, round(100 / daily - r.get('y10_real'), 4)))
    ck('excess_plausible_range', -20 < excess < 20, excess)
    ck('excess_not_from_reference_37_95', abs(excess - (100 / 37.95 - r.get('y10_real'))) > 0.005,
       'reference-derived would be %.4f' % (100 / 37.95 - r.get('y10_real')))

    # 日期有效性：关键 asof 必须可解析、不早于 2020、不晚于明天；日度估算价格日期与 price.asof 一致
    import datetime as _dt
    def _pd(s):
        for f in ('%m/%d/%Y', '%Y-%m-%d'):
            try: return _dt.datetime.strptime(str(s), f).date()
            except (ValueError, TypeError): pass
        return None
    _tomorrow = _dt.date.today() + _dt.timedelta(days=1)
    for label, v in (('nominal_date', r.get('nominal_date')), ('real_date', r.get('real_date')),
                     ('price_asof', d.get('price', {}).get('asof')),
                     ('daily_price_asof', c.get('daily_estimate_price_asof'))):
        pd_ = _pd(v)
        ck('asof_parsable_' + label, pd_ is not None and pd_ >= _dt.date(2020, 1, 1), v)
        if pd_:
            ck('asof_not_future_' + label, pd_ <= _tomorrow, v)
    pd_om = _pd(str(c.get('official_month')) + '-01')
    ck('asof_parsable_official_month', pd_om is not None and pd_om >= _dt.date(2020, 1, 1), c.get('official_month'))
    if pd_om:
        ck('asof_not_future_official_month', pd_om <= _tomorrow, c.get('official_month'))
    ck('daily_price_asof_matches_price', c.get('daily_estimate_price_asof') == d.get('price', {}).get('asof'),
       '%s vs %s' % (c.get('daily_estimate_price_asof'), d.get('price', {}).get('asof')))
    kept = d.get('kept_sources') or []
    for k in kept:
        ck('kept_source_marked_' + k, d.get('sources', {}).get(k, {}).get('status') == 'kept_last_valid'
           and d.get('sources', {}).get(k, {}).get('stale') is True, k)

    # 用户重点 2：分位 / σ / 回归压力统一口径
    cape_series = [v for _, v in d.get('series', {}).get('cape_monthly_1990', [])]
    ck('cape_series_present', len(cape_series) > 400, len(cape_series))
    if len(cape_series) > 400:
        ck('pct_current_from_daily', abs(s.get('pct_current') - round(pctl(cape_series, daily), 3)) < 1e-6,
           '%s vs %s' % (s.get('pct_current'), round(pctl(cape_series, daily), 3)))
    ck('sigma_pos_from_daily', abs(sg.get('pos_current') - round((daily - sg.get('mean1990')) / sg.get('std'), 4)) < 1e-6)
    ck('regression_from_daily', abs(sg.get('regression_pressure_current') - round(sg.get('mean1990') / daily - 1, 6)) < 1e-9)
    ck('std_method_sample', sg.get('std_method') == 'sample(n-1)')
    ck('sample_size_1990', s.get('n', 0) > 400 and s.get('from_') == '1990-01', s.get('n'))

    # 用户重点 3：参考图数据不参与正式计算
    # 全文只检查绝不该出现的两个值；其余用「数值字段扫描」避免 26.8865 命中 6.88 之类的子串误报。
    ck('no_reference_37_95_in_text', '37.95' not in raw)
    ck('no_reference_minus_0_145_in_text', '-0.145' not in raw)
    nums = []
    def collect(o):
        if isinstance(o, bool): return
        if isinstance(o, (int, float)): nums.append(float(o)); return
        if isinstance(o, dict):
            for v in o.values(): collect(v)
        elif isinstance(o, list):
            for v in o: collect(v)
    collect(d)
    for label, ref in (('37.95', 37.95), ('17.27', 17.27), ('6.88', 6.88), ('27.40', 27.40), ('44.20', 44.20)):
        ck('no_reference_numeric_' + label, not any(abs(v - ref) < 1e-9 for v in nums))
    ck('policy_reference_images', '不参与任何正式运行计算' in d.get('policy', {}).get('reference_images', ''))

    # 用户重点 4：XLS 校验闸门
    val = d.get('sources', {}).get('shiller', {}).get('validation', {})
    ck('xls_validation_ok', val.get('ok') is True and val.get('checks', 0) >= 15, val.get('checks'))
    ck('xls_summary_rows', val.get('summary', {}).get('rows', 0) > 1000, val.get('summary', {}).get('rows'))
    ck('xls_no_gaps', val.get('summary', {}).get('gaps') == 0, val.get('summary', {}).get('gaps'))

    # 用户重点 5：各源分别记录有效日期，旧数据不标最新（单源失败沿用允许 kept_last_valid）
    for key, src in d.get('sources', {}).items():
        ck('src_status_' + key, src.get('status') in ('ok', 'kept_last_valid'), src.get('status'))
        ck('src_asof_' + key, bool(src.get('asof')) and bool(src.get('asof_kind')), src.get('asof'))
        if key != 'cape_crosscheck':
            ck('src_stale_flag_' + key, isinstance(src.get('stale'), bool), src.get('stale'))
            if src.get('status') == 'kept_last_valid':
                ck('src_kept_must_stale_' + key, src.get('stale') is True, src.get('stale'))
    ck('freshness_rule', bool(d.get('freshness', {}).get('rule')))
    ck('rates_basis_documented', '100 / cape.daily_estimate' in r.get('basis', {}).get('shiller_earnings_yield', ''))
    ck('rates_asof_split', len(r.get('asof', {})) >= 4)

    # 用户重点 6 / 隐私：产物不含任何个人投资数据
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

    # 数值有效性：不得有 0 / NaN / 虚构值
    def finite(v): return isinstance(v, (int, float)) and math.isfinite(v)
    ck('all_key_values_finite_positive', all(finite(x) and x > 0 for x in
       (daily, official, r.get('y10'), r.get('y30'), r.get('y10_real'), d.get('price', {}).get('last_close'))))
    ck('price_asof', bool(d.get('price', {}).get('asof')))
    ck('hist_total_matches_sample', d.get('stats', {}).get('hist', {}).get('months_total') == s.get('n'))

    print('\nVALIDATED %s  bytes=%d  official=%.4f(%s)  daily=%.4f  excess=%.4fpp' % (
        d.get('generated_at'), p.stat().st_size, official, c.get('official_month'), daily, excess))
    if errs:
        print('VALIDATION FAILED: ' + '; '.join(errs)); return 1
    print('ALL ASSERTIONS PASSED'); return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else 'public/us_data.json'))
