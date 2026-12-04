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
    spx_daily='https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/var%20_INX=/US_MinKService.getDailyK?symbol=.INX&___qn=3',
    cape_crosscheck='https://raw.githubusercontent.com/quarcs-lab/macro102-site/main/data/ch17/fig17-3.csv',
)


def treasury_url(kind, year=None):
    """财政部官方 CSV 按年查询：年份动态生成（跨年自动切到新年份），绝不写死某一年。
    kind='nom' 为名义收益率曲线（10 Yr / 30 Yr），kind='real' 为实际收益率曲线（10 YR）。"""
    y = year or datetime.date.today().year
    t = 'daily_treasury_yield_curve' if kind == 'nom' else 'daily_treasury_real_yield_curve'
    return ('https://home.treasury.gov/resource-center/data-chart-center/interest-rates/'
            'daily-treasury-rates.csv/%d/all?type=%s&field_tdr_date_value=%d&page&_format=csv' % (y, t, y))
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


def get_treasury(kind, samples=False, force_fail=False):
    """kind='nom'|'real'。先查当前年份；年初当年数据未发布时自动回退上一年（年份自适应）。"""
    if force_fail: raise RuntimeError('simulated treasury failure')
    if samples:
        key = 'treasury_nom' if kind == 'nom' else 'treasury_real'
        raw, url = source_bytes(key, True), 'local_real_sample'
        rows = list(csv.DictReader(raw.decode('utf-8-sig', 'replace').splitlines()))
    else:
        raw = url = rows = None
        this_year = datetime.date.today().year
        for y in (this_year, this_year - 1):
            u = treasury_url(kind, y)
            try:
                b = curl(u, 60)
                rs = list(csv.DictReader(b.decode('utf-8-sig', 'replace').splitlines()))
                if rs and 'Date' in rs[0]:
                    raw, url, rows = b, u, rs
                    break
            except Exception:
                continue
        if raw is None:
            raise RuntimeError('treasury csv empty/invalid for %d and %d' % (this_year, this_year - 1))
    if not rows or 'Date' not in rows[0]: raise RuntimeError('empty/invalid treasury csv')
    need = ['10 Yr', '30 Yr'] if kind == 'nom' else ['10 YR']
    for c in need:
        if c not in rows[0]: raise RuntimeError('treasury missing column ' + c)
    return rows[0], len(rows), url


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


def _stale_forced(asof, now, max_days):
    """单源失败沿用上一版时：保留真实日期，强制 stale=True（旧数据绝不标「最新」）。"""
    si = stale_info(asof, now, max_days)
    si['stale'] = True
    si['reason'] = 'fetch failed, last valid data kept'
    return si


def build(samples=False, force_fail=None, prev=None):
    """各数据源独立更新：单一来源获取/校验失败时，只沿用上一版产物中该源的数据并标
    stale，绝不阻止其他有效源更新；仅当「失败且无上一版可用」才整体失败（保留旧产物）。
    prev = 上一版产物 JSON（dict）；main() 自动读取已存在的输出文件传入。"""
    now = datetime.datetime.now().astimezone()
    src, warn, kept = {}, [], []
    P = prev if isinstance(prev, dict) else {}
    psrcs = P.get('sources', {}) if isinstance(P.get('sources'), dict) else {}

    # ---------- 源 1：Shiller 官方月度（新月份自动进入；修订同样生效） ----------
    cape = None
    try:
        cape, sinfo = get_shiller(samples, force_fail == 'shiller')
    except Exception as e:
        warn.append('shiller 源失败（沿用上一版官方月度，标 stale）: ' + str(e)[:120])
    stats_from_prev = False
    if cape is not None:
        rows1990 = [x for x in cape if x['date'] >= '1990-01']
        s1990 = [x['cape'] for x in rows1990]
        m1990, sd = statistics.mean(s1990), statistics.stdev(s1990)   # 样本标准差 n-1
        official = cape[-1]['cape']
        base = next(x for x in reversed(cape) if x['price'])
        e10 = base['price'] / base['cape']
        base_date = base['date']
        vals_all = [x['cape'] for x in cape]
        cape_0808 = next((x['cape'] for x in cape if x['date'] == '2026-08'), None)
        cape_series = [[x['date'], x['cape']] for x in rows1990]
        rows10, rows20 = cape[-120:], cape[-240:]
        lo_b, hi_b = min(s1990), max(s1990)
        official_month = cape[-1]['date']
        src['shiller'] = dict(url=sinfo['url'], link_source=sinfo['link_source'], bytes=sinfo['bytes'],
                              asof=official_month, asof_kind='month', rows=len(cape), status='ok',
                              kind='official_monthly_CAPE',
                              validation=dict(ok=True, checks=len(sinfo['validation']['ole']['checks']) +
                                              len(sinfo['validation']['series']['checks']),
                                              warnings=sinfo['validation']['series']['warnings'],
                                              summary=sinfo['validation']['series']['summary']),
                              **stale_info(official_month, now, 70))
        for k in sinfo['validation']['series']['warnings']: warn.append('shiller: ' + k)
    else:
        # 沿用上一版：官方月度 / 序列 / 统计基准全部保留，仅日度派生随新行情 / 利率更新
        c_, sg_ = P.get('cape', {}), P.get('sigma', {})
        cape_series = P.get('series', {}).get('cape_monthly_1990')
        if not (cape_series and c_.get('official_value') and c_.get('implied_10y_real_earnings')
                and sg_.get('mean1990') and sg_.get('std')):
            raise RuntimeError('shiller 源失败且无上一版有效数据可用')
        s1990 = [v for _, v in cape_series]
        rows1990 = [{'date': m, 'cape': v} for m, v in cape_series]
        official = c_['official_value']
        e10 = c_['implied_10y_real_earnings']
        base_date = c_.get('daily_estimate_basis')
        m1990, sd = sg_['mean1990'], sg_['std']
        vals_all = rows10 = rows20 = None
        cape_0808 = None
        official_month = c_.get('official_month')
        psh = psrcs.get('shiller', {})
        src['shiller'] = dict(url=psh.get('url'), link_source=psh.get('link_source'),
                              asof=official_month, asof_kind='month', rows=psh.get('rows'),
                              status='kept_last_valid', kind='official_monthly_CAPE',
                              validation=psh.get('validation') or dict(ok=True, checks=0,
                                  summary=dict(rows=0, gaps=0), note='沿用上一版，校验记录随上一版数据保留'),
                              **_stale_forced(official_month, now, 70))
        kept.append('shiller')
        stats_from_prev = True

    # ---------- 源 2/3：财政部名义 / 实际利率（独立失败，年份自适应） ----------
    pr = P.get('rates', {}) if isinstance(P.get('rates'), dict) else {}
    nom = real = None
    try:
        nom, nom_n, nom_url = get_treasury('nom', samples, force_fail == 'treasury')
    except Exception as e:
        warn.append('treasury nominal 源失败（沿用上一版）: ' + str(e)[:120])
    try:
        real, real_n, real_url = get_treasury('real', samples, force_fail == 'treasury')
    except Exception as e:
        warn.append('treasury real 源失败（沿用上一版）: ' + str(e)[:120])
    if nom is None:
        if not (pr.get('y10') and pr.get('y30') and pr.get('nominal_date')):
            raise RuntimeError('treasury nominal 失败且无上一版有效数据')
        nom = {'Date': pr['nominal_date'], '10 Yr': pr['y10'], '30 Yr': pr['y30']}
        pt = psrcs.get('treasury_nominal', {})
        nom_n, nom_url = pt.get('rows'), pt.get('url')
        kept.append('treasury_nominal')
        src['treasury_nominal'] = dict(url=nom_url, asof=pr['nominal_date'], asof_kind='day', rows=nom_n,
                                       status='kept_last_valid', columns=['10 Yr', '30 Yr'],
                                       **_stale_forced(pr['nominal_date'], now, 10))
    else:
        src['treasury_nominal'] = dict(url=nom_url, asof=nom['Date'], asof_kind='day', rows=nom_n,
                                       status='ok', columns=['10 Yr', '30 Yr'], **stale_info(nom['Date'], now, 10))
    if real is None:
        if not (pr.get('y10_real') and pr.get('real_date')):
            raise RuntimeError('treasury real 失败且无上一版有效数据')
        real = {'Date': pr['real_date'], '10 YR': pr['y10_real']}
        pt = psrcs.get('treasury_real', {})
        real_n, real_url = pt.get('rows'), pt.get('url')
        kept.append('treasury_real')
        src['treasury_real'] = dict(url=real_url, asof=pr['real_date'], asof_kind='day', rows=real_n,
                                    status='kept_last_valid', columns=['10 YR'],
                                    note='Par Real Yield Curve，非 FRED DFII10',
                                    **_stale_forced(pr['real_date'], now, 10))
    else:
        src['treasury_real'] = dict(url=real_url, asof=real['Date'], asof_kind='day', rows=real_n,
                                    status='ok', columns=['10 YR'],
                                    note='Par Real Yield Curve，非 FRED DFII10', **stale_info(real['Date'], now, 10))

    # ---------- 源 4：标普500 日线 ----------
    pp = P.get('price', {}) if isinstance(P.get('price'), dict) else {}
    px_raw = None
    try:
        px_raw, px_url = get_spx(samples, force_fail == 'spx')
    except Exception as e:
        warn.append('spx 源失败（沿用上一版）: ' + str(e)[:120])
    if px_raw is not None:
        px_asof = px_raw[-1]['d']
        last_close = float(px_raw[-1]['c'])
        px_monthly = {}
        for x in px_raw:
            px_monthly[x['d'][:7]] = float(x['c'])
        price_series = [[k, v] for k, v in sorted(px_monthly.items())]
        hi_px = max(px_raw, key=lambda x: float(x['h']))
        lo_1y = min([x for x in px_raw if x['d'] >= '2025-12-01'], key=lambda x: float(x['l']))
        src['spx_daily'] = dict(url=px_url, asof=px_asof, asof_kind='day', rows=len(px_raw),
                                status='ok', first=px_raw[0]['d'],
                                kind='JSONP（无 CORS 头，后台抓取后静态分发）',
                                **stale_info(px_asof, now, 10))
    else:
        if not (pp.get('last_close') and pp.get('asof')):
            raise RuntimeError('spx 失败且无上一版有效数据')
        px_asof = pp['asof']
        last_close = float(pp['last_close'])
        price_series = P.get('series', {}).get('spx_monthly') or []
        hi_px = {'h': float(pp.get('high_2004plus') or 0), 'd': pp.get('high_2004plus_date')}
        lo_1y = {'l': float(pp.get('low_1y') or 0), 'd': pp.get('low_1y_date')}
        kept.append('spx_daily')
        psp = psrcs.get('spx_daily', {})
        src['spx_daily'] = dict(url=psp.get('url'), asof=px_asof, asof_kind='day', rows=psp.get('rows'),
                                status='kept_last_valid', first=psp.get('first'),
                                kind='JSONP（无 CORS 头，后台抓取后静态分发）',
                                **_stale_forced(px_asof, now, 10))
    try:
        cc = source_bytes('cape_crosscheck', samples).decode('utf-8', 'replace').strip().splitlines()
        src['cape_crosscheck'] = dict(url=URLS['cape_crosscheck'], asof=cc[-1].split(',')[0],
                                      asof_kind='month', rows=len(cc) - 1, status='ok',
                                      kind='仅交叉校验，不参与正式计算')
    except Exception as e:
        warn.append('CAPE 交叉校验源不可用（不影响主源）: ' + str(e)[:80])

    # ---------- 独立计算：全部基于自行获取的真实数据 ----------
    M, SD = round(m1990, 4), round(sd, 4)   # 产物对外口径：所有派生指标统一用取整后的均值/标准差，保证可从产物字段精确复算

    # 日度估算 CAPE：最新真实收盘 / 由官方月均价格与官方 CAPE 反推的 10 年平均实际盈利
    CURRENT = round(last_close / e10, 4)    # ← 唯一「当前 CAPE」口径
    y10, y30, y10r = float(nom['10 Yr']), float(nom['30 Yr']), float(real['10 YR'])

    sey = 100 / CURRENT                     # 席勒盈利收益率（统一口径）
    excess = sey - y10r                     # 超额席勒收益率（统一口径）
    if not cape_0808 and not stats_from_prev:
        cape_0808 = next((x['cape'] for x in cape if x['date'] == '2026-08'), None)
    if not cape_0808:
        # 沿用上一版时由旧回撤值反推 2026-08 锚点（与前端 usRecalc 同口径）
        dd, cur = P.get('cape', {}).get('cape_drawdown_from_2026_08_pct'), P.get('cape', {}).get('current')
        cape_0808 = (cur / (1 + dd / 100)) if (cur and dd is not None and dd > -99) else None

    if stats_from_prev:
        stats_out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in P.get('stats', {}).items()}
        stats_out['1990年以来']['pct_current'] = round(pctl(s1990, CURRENT), 3)
        stats_out['1990年以来']['pct_official'] = round(pctl(s1990, official), 3)
    else:
        nb = 40
        w = (hi_b - lo_b) / nb
        hist = [0] * nb
        for c in s1990:
            k = int((c - lo_b) / w)
            if k == nb: k = nb - 1          # 最大值恰落在右边界，归入最后一个区间
            if 0 <= k < nb: hist[k] += 1
        stats_out = {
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
        }

    return dict(
        schema='wb_us_market_data', ver=2, generated_at=now.isoformat(timespec='seconds'),
        note='公共历史数据，后台自动生成；不含任何用户持仓/资金/分享码/成交/网格；不可用于恢复',
        kept_sources=kept,
        policy=dict(
            official_vs_daily='官方月度 CAPE 与日度估算严格分开；首页=日度估算，详情=官方月度',
            current_cape_basis='cape.daily_estimate（自行计算，非参考图数值）',
            derived_unified_on='cape.daily_estimate：分位/σ/回归压力/盈利收益率/超额收益率/估值回撤全部同一口径',
            std_method='样本标准差 (n-1)，样本 1990-01 起',
            percentile_method='严格小于当前值的样本占比',
            reference_images='参考图数值仅用于首次交叉验证；未写入本文件，不参与任何正式运行计算',
            budget_coefficients='建仓预算系数为可调整候选策略，非经确认的正式投资规则',
            per_source_independent='各数据源独立更新；单源失败沿用上一版该源数据并标 stale，不阻止其他源更新',
            no_personal_data=True),
        sources=src, warnings=warn,
        cape=dict(
            official_month=official_month, official_value=official,
            official_asof_kind='month',
            daily_estimate=CURRENT, daily_estimate_price_asof=px_asof,
            daily_estimate_basis=base_date, implied_10y_real_earnings=round(e10, 4),
            daily_estimate_note='日度估算＝最新真实收盘 ÷ 官方月均价格/CAPE 反推的 10 年平均实际盈利；不得冒充官方月度值',
            current=CURRENT, current_is='daily_estimate',
            cape_drawdown_from_2026_08_pct=round((CURRENT / cape_0808 - 1) * 100, 4) if cape_0808 else None),
        stats=stats_out,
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
            asof=dict(shiller_earnings_yield=px_asof, excess_shiller_yield_pp=real['Date'],
                      pe10_bond=nom['Date'], pe30_bond=nom['Date'], term_spread_bp=nom['Date']),
            note='实际利率为财政部 Par Real Yield Curve 10 YR，非 FRED DFII10；不得用名义利率替代'),
        price=dict(asof=px_asof, last_close=last_close, rows=src['spx_daily'].get('rows'),
                   coverage_from=src['spx_daily'].get('first'),
                   high_2004plus=float(hi_px['h']), high_2004plus_date=hi_px['d'],
                   drawdown_from_high_pct=round((last_close / float(hi_px['h']) - 1) * 100, 3),
                   low_1y=float(lo_1y['l']), low_1y_date=lo_1y['d'],
                   rebound_from_low_pct=round((last_close / float(lo_1y['l']) - 1) * 100, 3),
                   note='日线仅 2004-01-02 起；价格回撤与估值回撤不同口径，不可混用'),
        series=dict(cape_monthly_1990=cape_series, spx_monthly=price_series,
                    cape_note='1990-01 起官方月度 CAPE 真实序列', price_note='新浪日线按月取最后一根收盘'),
        freshness=dict(
            rule='每个源独立记录 asof / asof_kind / stale / age_days；stale=true 的源在页面标「上次有效」，不标「最新」；单源失败沿用上一版真实日期',
            generated_at=now.isoformat(timespec='seconds'),
            sources={k: dict(asof=v.get('asof'), asof_kind=v.get('asof_kind'), status=v.get('status'),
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
        prev = None
        try:
            if out.exists():
                prev = json.loads(out.read_text(encoding='utf-8'))
        except Exception:
            prev = None
        data = build(a.samples, a.force_fail, prev)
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
