"""指数监控 · 美股建仓观察 公共数据生成器（v2）

真实抓取 → XLS/CSV 完整性校验 → 独立计算 → 生成静态 us_data.json。
任一关键源失败或校验不通过时保留上次有效数据，绝不写 0 值 / 虚构值。

口径（用户 2026-12-01 确认）：
  1. 官方月度 CAPE 与日度估算 CAPE 严格分开；首页展示日度估算，详情展示官方月度。
  2. 所有派生指标（分位 / σ 位置 / 回归压力 / 席勒盈利收益率 / 超额席勒收益率 /
     估值回撤）统一以「自算日度估算 CAPE」为当前值，不混用参考图或其它口径。
  3. 参考图数值只用于首次交叉验证，不写入产物、不参与任何正式运行计算。
  4. 标准差统一用样本标准差 (n-1)，分位统一用「严格小于当前值的样本占比」。
  5. 各数据源分别记录有效日期(asof)与 stale 判定，旧数据不得标为「最新」。
  6. 产物不含任何用户持仓 / 资金 / sharecode / 成交 / 网格数据。

用法：
  python us_build.py --out public/us_data.json                 # 真实网络抓取
  python us_build.py --out public/us_data.json --samples      # 用已保存的真实响应样本（可重复）
  python us_build.py --out public/us_data.json --force-fail shiller   # 失败回退演练
"""
import argparse, csv, datetime, json, math, pathlib, re, statistics, subprocess, sys

D = pathlib.Path(__file__).parent
sys.path.insert(0, str(D))
from parse_xls import OLE, parse_workbook, validate_ole, validate_series

SHILLER_FALLBACK = ('https://img1.wsimg.com/blobby/go/e5e77e0b-59d1-44d9-ab25-4763ac982e53/'
                    'downloads/249997aa-1eef-4237-93ec-2d319f7881ab/ie_data.xls?ver=1794837439406')
URLS = dict(
    shiller_page='https://shillerdata.com/',
    treasury_nom='https://home.treasury.gov/resource-center/data-chart-center/interest-rates/'
                 'daily-treasury-rates.csv/2026/all?type=daily_treasury_yield_curve&field_tdr_date_value=2026&page&_format=csv',
    treasury_real='https://home.treasury.gov/resource-center/data-chart-center/interest-rates/'
                  'daily-treasury-rates.csv/2026/all?type=daily_treasury_real_yield_curve&field_tdr_date_value=2026&page&_format=csv',
    spx_daily='https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20_INX=/US_MinKService.getDailyK?symbol=.INX&___qn=3',
    cape_crosscheck='https://raw.githubusercontent.com/quarcs-lab/macro102-site/main/data/ch17/fig17-3.csv',
)
SAMPLES = dict(
    shiller=D / 'ie_data_latest.xls',
    treasury_nom=D / 'probe/d_treasury_csv',
    treasury_real=D / 'probe/d3_treasury_real2',
    spx_daily=D / 'probe/d3_sina_inx',
    cape_crosscheck=D / 'probe/d3_gh_macro_cape',
)


def curl(url, timeout=90):
    p = subprocess.run(['curl', '-sS', '--max-time', str(timeout), '-A', 'Mozilla/5.0', url],
                       capture_output=True)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError('fetch failed: ' + p.stderr.decode('utf-8', 'replace')[:120])
    return p.stdout


def source_bytes(key, samples=False):
    if samples:
        p = SAMPLES[key]
        if not p.exists(): raise RuntimeError('sample missing: ' + str(p))
        return p.read_bytes()
    return curl(URLS.get(key, key), 120 if key == 'shiller_page' else 60)


def extract_cape(raw, samples=False):
    """解析官方 xls 并跑完整校验；校验不通过直接抛错（触发保留旧数据）。"""
    ole = OLE(raw)
    wbe = next((e for e in ole.entries if e['name'] in ('Workbook', 'Book')), None)
    if not wbe: raise RuntimeError('no Workbook stream')
    wb = ole.stream(wbe)
    v_ole = validate_ole(ole, wb)
    if v_ole['errors']: raise RuntimeError('OLE validation failed: ' + '; '.join(v_ole['errors']))
    sh = parse_workbook(wb)['Data']
    cells, out = sh['cells'], []
    for r in range(8, sh['maxr'] + 1):
        yf, c = cells.get((r, 5)), cells.get((r, 12))
        if not yf or not c or yf < 1800 or c <= 0: continue
        y = int(yf); m = round((yf - y) * 12) + 1
        if m > 12: y += 1; m = 1
        p = cells.get((r, 1))
        out.append(dict(date=f'{y}-{m:02d}', cape=round(c, 4),
                        price=round(p, 4) if p and 0 < p < 200000 else None,
                        earnings=cells.get((r, 3)), cpi=cells.get((r, 4))))
    v = validate_series(out, sh)
    if v['errors']: raise RuntimeError('CAPE series validation failed: ' + '; '.join(v['errors']))
    if len(out) < 100 or out[-1]['date'] < '2020-01':
        raise RuntimeError('CAPE series too short or stale: ' + str(out[-1] if out else None))
    return out, dict(ole=v_ole, series=v)


def get_shiller(samples=False, force_fail=False):
    if force_fail: raise RuntimeError('simulated shiller failure')
    if samples:
        raw, url, link_src = SAMPLES['shiller'].read_bytes(), str(SAMPLES['shiller']), 'local_real_sample'
    else:
        link_src = 'page'
        try:
            html = curl(URLS['shiller_page'], 30).decode('utf-8', 'replace')
            m = re.search(r'href="([^"]*ie_data\.xls[^"]*)"', html)
            if not m: raise RuntimeError('download link not found')
            url = m.group(1).replace('&amp;', '&')
        except Exception:
            url, link_src = SHILLER_FALLBACK, 'cached_fallback'
        raw = curl(url, 120)
    if raw[:8] != bytes.fromhex('d0cf11e0a1b11ae1'):
        raise RuntimeError('not an OLE2 xls')
    cape, validation = extract_cape(raw, samples)
    return cape, dict(url=url, link_source=link_src, bytes=len(raw), validation=validation)


def get_treasury(key, samples=False, force_fail=False):
    if force_fail: raise RuntimeError('simulated treasury failure')
    raw = source_bytes(key, samples)
    txt = raw.decode('utf-8', 'replace')
    rows = list(csv.DictReader(txt.splitlines()))
    if not rows or 'Date' not in rows[0]: raise RuntimeError('empty/invalid treasury csv')
    need = ['10 Yr', '30 Yr'] if key == 'treasury_nom' else ['10 YR']
    for c in need:
        if c not in rows[0]: raise RuntimeError('treasury missing column ' + c)
    return rows[0], len(rows), URLS[key]


def get_spx(samples=False, force_fail=False):
    if force_fail: raise RuntimeError('simulated spx failure')
    txt = source_bytes('spx_daily', samples).decode('utf-8', 'replace')
    m = re.search(r'=\s*\((\[.*\])\)', txt, re.S)
    if not m: raise RuntimeError('bad spx jsonp')
    a = json.loads(m.group(1))
    if len(a) < 100: raise RuntimeError('spx series too short')
    for x in a:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', x.get('d', '')): raise RuntimeError('bad spx date')
        if not (float(x['c']) > 0 and float(x['h']) > 0): raise RuntimeError('bad spx price')
    return a, URLS['spx_daily']


def pctl(vals, x):
    """统一口径：严格小于当前值的样本占比。"""
    return sum(1 for v in vals if v < x) / len(vals) * 100


def quant(vals, q):
    s = sorted(vals); h = (len(s) - 1) * q; lo = math.floor(h)
    return s[lo] + (h - lo) * (s[min(lo + 1, len(s) - 1)] - s[lo])


def parse_date(s):
    s = str(s).strip()
    for f in ('%Y-%m-%d', '%m/%d/%Y', '%Y-%m'):
        try: return datetime.datetime.strptime(s, f).date()
        except ValueError: pass
    return None


def stale_info(asof, now, max_days):
    d = parse_date(asof)
    if not d: return dict(stale=True, reason='unparsable_asof')
    age = (now.date() - d).days
    return dict(stale=age > max_days, age_days=age, asof_iso=d.isoformat(), max_age_days=max_days)


def build(samples=False, force_fail=None):
    now = datetime.datetime.now().astimezone()
    src, warn = {}, []
    cape, sinfo = get_shiller(samples, force_fail == 'shiller')
    src['shiller'] = dict(url=sinfo['url'], link_source=sinfo['link_source'], bytes=sinfo['bytes'],
                          asof=cape[-1]['date'], asof_kind='month', rows=len(cape), status='ok',
                          kind='official_monthly_CAPE',
                          validation=dict(ok=True, checks=len(sinfo['validation']['ole']['checks']) +
                                          len(sinfo['validation']['series']['checks']),
                                          warnings=sinfo['validation']['series']['warnings'],
                                          summary=sinfo['validation']['series']['summary']),
                          **stale_info(cape[-1]['date'], now, 70))
    for k in sinfo['validation']['series']['warnings']: warn.append('shiller: ' + k)

    nom, nom_n, nom_url = get_treasury('treasury_nom', samples, force_fail == 'treasury')
    real, real_n, real_url = get_treasury('treasury_real', samples, force_fail == 'treasury')
    src['treasury_nominal'] = dict(url=nom_url, asof=nom['Date'], asof_kind='day', rows=nom_n,
                                   status='ok', columns=['10 Yr', '30 Yr'], **stale_info(nom['Date'], now, 10))
    src['treasury_real'] = dict(url=real_url, asof=real['Date'], asof_kind='day', rows=real_n,
                                status='ok', columns=['10 YR'],
                                note='Par Real Yield Curve，非 FRED DFII10', **stale_info(real['Date'], now, 10))
    px_raw, px_url = get_spx(samples, force_fail == 'spx')
    src['spx_daily'] = dict(url=px_url, asof=px_raw[-1]['d'], asof_kind='day', rows=len(px_raw),
                            status='ok', first=px_raw[0]['d'], kind='JSONP（无 CORS 头，后台抓取后静态分发）',
                            **stale_info(px_raw[-1]['d'], now, 10))
    try:
        cc = source_bytes('cape_crosscheck', samples).decode('utf-8', 'replace').strip().splitlines()
        src['cape_crosscheck'] = dict(url=URLS['cape_crosscheck'], asof=cc[-1].split(',')[0],
                                      asof_kind='month', rows=len(cc) - 1, status='ok',
                                      kind='仅交叉校验，不参与正式计算')
    except Exception as e:
        warn.append('CAPE 交叉校验源不可用（不影响主源）: ' + str(e)[:80])

    # ---------- 独立计算：全部基于自行获取的真实数据 ----------
    vals_all = [x['cape'] for x in cape]
    def sub(after=None, months=None):
        v = [x for x in cape if (after is None or x['date'] >= after)]
        return v[-months:] if months else v
    rows1990, rows10, rows20 = sub('1990-01'), sub(months=120), sub(months=240)
    s1990 = [x['cape'] for x in rows1990]
    m1990, sd = statistics.mean(s1990), statistics.stdev(s1990)   # 样本标准差 n-1
    M, SD = round(m1990, 4), round(sd, 4)   # 产物对外口径：所有派生指标统一用取整后的均值/标准差，保证可从产物字段精确复算
    official = cape[-1]['cape']

    # 日度估算 CAPE：最新真实收盘 / 由官方月均价格与官方 CAPE 反推的 10 年平均实际盈利
    base = next(x for x in reversed(cape) if x['price'])
    e10 = base['price'] / base['cape']
    last_close = float(px_raw[-1]['c'])
    daily = last_close / e10
    CURRENT = round(daily, 4)          # ← 唯一「当前 CAPE」口径
    y10, y30, y10r = float(nom['10 Yr']), float(nom['30 Yr']), float(real['10 YR'])

    sey = 100 / CURRENT               # 席勒盈利收益率（统一口径）
    excess = sey - y10r               # 超额席勒收益率（统一口径）≈ -0.158
    cape_0808 = next((x['cape'] for x in cape if x['date'] == '2026-08'), None)

    # 40 区间频率分布（区间边界由真实数据 min/max 自算，不引用参考图参数）
    lo_b, hi_b, nb = min(s1990), max(s1990), 40
    w = (hi_b - lo_b) / nb
    hist = [0] * nb
    for c in s1990:
        k = int((c - lo_b) / w)
        if k == nb: k = nb - 1          # 最大值恰落在右边界，归入最后一个区间
        if 0 <= k < nb: hist[k] += 1

    # 月频序列（前端自绘 SVG，控制体积）
    cape_series = [[x['date'], x['cape']] for x in rows1990]
    px_monthly = {}
    for x in px_raw:
        px_monthly[x['d'][:7]] = float(x['c'])
    price_series = [[k, v] for k, v in sorted(px_monthly.items())]

    hi_px = max(px_raw, key=lambda x: float(x['h']))
    lo_1y = min([x for x in px_raw if x['d'] >= '2025-12-01'], key=lambda x: float(x['l']))

    return dict(
        schema='wb_us_market_data', ver=2, generated_at=now.isoformat(timespec='seconds'),
        note='公共历史数据，后台自动生成；不含任何用户持仓/资金/分享码/成交/网格；不可用于恢复',
        policy=dict(
            official_vs_daily='官方月度 CAPE 与日度估算严格分开；首页=日度估算，详情=官方月度',
            current_cape_basis='cape.daily_estimate（自行计算，非参考图数值）',
            derived_unified_on='cape.daily_estimate：分位/σ/回归压力/盈利收益率/超额收益率/估值回撤全部同一口径',
            std_method='样本标准差 (n-1)，样本 1990-01 起',
            percentile_method='严格小于当前值的样本占比',
            reference_images='参考图数值仅用于首次交叉验证；未写入本文件，不参与任何正式运行计算',
            budget_coefficients='建仓预算系数为可调整候选策略，非经确认的正式投资规则',
            no_personal_data=True),
        sources=src, warnings=warn,
        cape=dict(
            official_month=cape[-1]['date'], official_value=official,
            official_asof_kind='month',
            daily_estimate=CURRENT, daily_estimate_price_asof=px_raw[-1]['d'],
            daily_estimate_basis=base['date'], implied_10y_real_earnings=round(e10, 4),
            daily_estimate_note='日度估算＝最新真实收盘 ÷ 官方月均价格/CAPE 反推的 10 年平均实际盈利；不得冒充官方月度值',
            current=CURRENT, current_is='daily_estimate',
            cape_drawdown_from_2026_08_pct=round((CURRENT / cape_0808 - 1) * 100, 4) if cape_0808 else None),
        stats={
            '1990年以来': dict(n=len(s1990), from_=rows1990[0]['date'], to=rows1990[-1]['date'],
                mean=round(m1990, 4), std_sample=round(sd, 4), std_pop=round(statistics.pstdev(s1990), 4),
                median=round(statistics.median(s1990), 4),
                p10=round(quant(s1990, .10), 4), p50=round(quant(s1990, .50), 4), p90=round(quant(s1990, .90), 4),
                min=round(min(s1990), 4), max=round(max(s1990), 4),
                pct_current=round(pctl(s1990, CURRENT), 3), pct_official=round(pctl(s1990, official), 3)),
            '近10年': dict(n=len(rows10), from_=rows10[0]['date'], to=rows10[-1]['date'],
                mean=round(statistics.mean([x['cape'] for x in rows10]), 4),
                min=round(min(x['cape'] for x in rows10), 4)),
            '近20年': dict(n=len(rows20), from_=rows20[0]['date'], to=rows20[-1]['date'],
                mean=round(statistics.mean([x['cape'] for x in rows20]), 4),
                min=round(min(x['cape'] for x in rows20), 4)),
            '全历史': dict(n=len(vals_all), from_=cape[0]['date'], to=cape[-1]['date'],
                mean=round(statistics.mean(vals_all), 4), max=round(max(vals_all), 4),
                min=round(min(vals_all), 4),
                note='统计起点 1881-01（Shiller 官方序列首月）；独立计算，不与未注明起点的参考均值强行匹配'),
            'hist': dict(bins=nb, lo=lo_b, hi=hi_b, width=round(w, 4),
                         months_total=sum(hist), computed=hist,
                         note='1990 年以来真实月度 CAPE 重新分箱；区间上下界由样本 min/max 自算，不引用参考图参数'),
        },
        sigma=dict(mean1990=M, std=SD, std_method='sample(n-1)',
                   pos_current=round((CURRENT - M) / SD, 4),
                   regression_pressure_current=round(M / CURRENT - 1, 6),
                   pos_official=round((official - M) / SD, 4),
                   regression_pressure_official=round(M / official - 1, 6),
                   note='pos/regression 均以日度估算为当前值；official 两值仅作口径对照，不用于首页'),
        bands=dict(p10=round(quant(s1990, .10), 4), p50=round(quant(s1990, .50), 4),
                   p90=round(quant(s1990, .90), 4), min=round(min(s1990), 4), max=round(max(s1990), 4),
                   method='1990-01 起线性插值分位；各期盈利基础动态'),
        rates=dict(
            nominal_date=nom['Date'], y10=y10, y30=y30, real_date=real['Date'], y10_real=y10r,
            nominal_asof_kind='day', real_asof_kind='day',
            shiller_earnings_yield=round(sey, 4), pe10_bond=round(100 / y10, 4),
            pe30_bond=round(100 / y30, 4), term_spread_bp=round((y30 - y10) * 100, 3),
            excess_shiller_yield_pp=round(excess, 4),
            basis=dict(shiller_earnings_yield='100 / cape.daily_estimate',
                       excess_shiller_yield_pp='100 / cape.daily_estimate − treasury_real.y10_real',
                       pe10_bond='100 / treasury_nominal.y10', pe30_bond='100 / treasury_nominal.y30',
                       term_spread_bp='(y30 − y10) × 100'),
            asof=dict(shiller_earnings_yield=px_raw[-1]['d'], excess_shiller_yield_pp=real['Date'],
                      pe10_bond=nom['Date'], pe30_bond=nom['Date'], term_spread_bp=nom['Date']),
            note='实际利率为财政部 Par Real Yield Curve 10 YR，非 FRED DFII10；不得用名义利率替代'),
        price=dict(asof=px_raw[-1]['d'], last_close=last_close, rows=len(px_raw),
                   coverage_from=px_raw[0]['d'],
                   high_2004plus=float(hi_px['h']), high_2004plus_date=hi_px['d'],
                   drawdown_from_high_pct=round((last_close / float(hi_px['h']) - 1) * 100, 3),
                   low_1y=float(lo_1y['l']), low_1y_date=lo_1y['d'],
                   rebound_from_low_pct=round((last_close / float(lo_1y['l']) - 1) * 100, 3),
                   note='日线仅 2004-01-02 起；价格回撤与估值回撤不同口径，不可混用'),
        series=dict(cape_monthly_1990=cape_series, spx_monthly=price_series,
                    cape_note='1990-01 起官方月度 CAPE 真实序列', price_note='新浪日线按月取最后一根收盘'),
        freshness=dict(
            rule='每个源独立记录 asof / asof_kind / stale / age_days；stale=true 的源在页面标「上次有效」，不标「最新」',
            generated_at=now.isoformat(timespec='seconds'),
            sources={k: dict(asof=v.get('asof'), asof_kind=v.get('asof_kind'),
                             stale=v.get('stale'), age_days=v.get('age_days')) for k, v in src.items()}),
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=str(D / 'out/us_data.json'))
    ap.add_argument('--samples', action='store_true', help='使用已保存的真实响应样本（离线可重复）')
    ap.add_argument('--force-fail', choices=['shiller', 'treasury', 'spx'])
    a = ap.parse_args()
    out = pathlib.Path(a.out); out.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = build(a.samples, a.force_fail)
        tmp = out.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
        tmp.replace(out)
        print('BUILD OK  generated_at=%s  official=%s(%s)  daily_est=%s  excess=%.4fpp  out=%s bytes=%d' % (
            data['generated_at'], data['cape']['official_value'], data['cape']['official_month'],
            data['cape']['daily_estimate'], data['rates']['excess_shiller_yield_pp'], out, out.stat().st_size))
        for k, v in data['sources'].items():
            print('  SRC %-18s %-4s rows=%-6s asof=%-12s stale=%s age=%s' % (
                k, v.get('status'), v.get('rows'), v.get('asof'), v.get('stale'), v.get('age_days')))
        if data['warnings']: print('  WARN', data['warnings'])
        return 0
    except Exception as e:
        msg = 'BUILD FAILED %s: %s' % (datetime.datetime.now().astimezone().isoformat(timespec='seconds'), e)
        print(msg)
        if out.exists():
            keep = json.loads(out.read_text('utf-8'))
            keep['stale_since'] = msg
            out.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding='utf-8')
            print('  KEPT last valid data generated_at=%s (stale_since written, no fabricated values)' % keep['generated_at'])
        else:
            print('  NO previous valid data; generated no file (no fabricated values)')
        return 3


if __name__ == '__main__':
    sys.exit(main())
