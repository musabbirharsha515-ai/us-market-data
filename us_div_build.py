# -*- coding: utf-8 -*-
"""股息率公共数据生成器 · GitHub Actions 版（2026-12-04）。

数据源（用户已确定，不再寻找）：
  · 历史：DataHub / Robert Shiller 主接口（302 需跟随）
          备用：GitHub raw datasets/s-and-p-500
          兜底：仓库内置 data.csv（初始历史快照，标注 stale，绝不伪造新月份）
  · 利率：美国财政部官方 CSV，年份动态生成（跨年自动切换，不写死某一年）
          单源失败沿用上一版该源数据并标 stale
  · FRED DGS10/DGS30/DFII10 仅作交叉验证来源，不参与正式计算

口径（严格）：
  · 历史股息率 = 同期 Dividend / SP500 * 100（Dividend 已是年化点数，绝不乘 12）
  · 分红缺失月份直接排除；计算当前值时向前寻找最新有效分红；不补零、不伪造
  · CAPE / 盈利 / 分红 / 价格的最新有效日期分别识别（CSV 末尾常见分红先缺失）

产物 public/us_div.json（轻量，不含完整 series，完整历史内嵌前端随页面发布）：
  append   = 相对前端内置基准（div_builtin.json 末月）新增的有效分红月份
  revised  = 相对内置基准被修订的已有月份（Shiller 回填 Earnings / Dividend 时生效）
  rates    = 财政部最新三项利率（失败沿用上一版真实日期与数值）
失败：保留上次有效产物，绝不发布空文件 / 错误零值 / 模拟数据 / 损坏数据。
"""
import argparse, csv, datetime, json, pathlib, re, subprocess, sys

D = pathlib.Path(__file__).resolve().parent
DATAHUB = 'https://datahub.io/core/s-and-p-500/_r/-/data/data.csv'
DATAHUB_RAW = 'https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv'
LOW_REFS = [('2002-10', '互联网泡沫破裂'), ('2009-03', '全球金融危机'),
            ('2020-03', '疫情冲击'), ('2022-10', '加息周期')]


def curl(url, timeout=90):
    # DataHub 返回 302，必须 -L 跟随
    p = subprocess.run(['curl', '-sSL', '--max-time', str(timeout), '-A', 'Mozilla/5.0', url],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError('fetch failed: %s' % p.stderr.decode('utf-8', 'replace')[:200])
    return p.stdout


def treasury_url(kind, year=None):
    """财政部官方 CSV 按年查询：年份动态生成（跨年自动切换），绝不写死某一年。"""
    y = year or datetime.date.today().year
    t = 'daily_treasury_yield_curve' if kind == 'nom' else 'daily_treasury_real_yield_curve'
    return ('https://home.treasury.gov/resource-center/data-chart-center/interest-rates/'
            'daily-treasury-rates.csv/%d/all?type=%s&field_tdr_date_value=%d&page&_format=csv' % (y, t, y))


def ym_of(s):
    """'YYYY-MM-DD' / 'YYYY-MM' -> 'YYYY-MM'"""
    m = re.match(r'^(\d{4})-(\d{1,2})', str(s).strip())
    if not m:
        raise ValueError('bad date: %r' % s)
    return '%04d-%02d' % (int(m.group(1)), int(m.group(2)))


def ym_num(s):
    y, m = s.split('-')
    return int(y) * 12 + int(m)


def num(x):
    try:
        v = float(str(x).strip())
        return v if v > 0 else None
    except (ValueError, TypeError):
        return None


def read_csv(path_or_bytes):
    if isinstance(path_or_bytes, (bytes, bytearray)):
        txt = path_or_bytes.decode('utf-8-sig', 'replace')
    else:
        txt = pathlib.Path(path_or_bytes).read_text(encoding='utf-8-sig')
    rows = list(csv.DictReader(txt.splitlines()))
    need = ['Date', 'SP500', 'Dividend']
    for c in need:
        if c not in rows[0]:
            raise ValueError('CSV missing column ' + c)
    return rows


def parse_history(rows):
    """严格解析：连续性、缺失排除、不补零、各源最新有效日期分别识别。"""
    recs, excluded = [], []
    for r in rows:
        d = ym_of(r['Date'])
        px, dv = num(r.get('SP500')), num(r.get('Dividend'))
        er, pe = num(r.get('Earnings')), num(r.get('PE10'))
        if px is None:
            raise ValueError('SP500 missing/invalid at %s' % d)
        if dv is None:
            excluded.append(d)                      # 分红缺失月份：直接排除
            recs.append(dict(m=d, px=px, dv=None, er=er, pe=pe, y=None))
            continue
        recs.append(dict(m=d, px=px, dv=dv, er=er, pe=pe, y=round(dv / px * 100, 4)))

    # 连续性：月份必须逐月递增 1（排除的分红行仍占月份位置）
    for i in range(1, len(recs)):
        if ym_num(recs[i]['m']) - ym_num(recs[i - 1]['m']) != 1:
            raise ValueError('history gap between %s and %s' % (recs[i - 1]['m'], recs[i]['m']))

    valid = [x for x in recs if x['y'] is not None]
    if len(valid) < 1000:
        raise ValueError('too few valid dividend months: %d' % len(valid))
    if recs[0]['m'] != '1871-01':
        raise ValueError('unexpected history start: %s' % recs[0]['m'])

    def last_valid(field):
        for x in reversed(recs):
            if x.get(field) is not None:
                return x['m']
        return None

    latest = valid[-1]
    return dict(
        recs=recs, valid=valid, excluded=[x for x in excluded],
        start=recs[0]['m'], csv_last=recs[-1]['m'],
        dividend_last=latest['m'], earnings_last=last_valid('er'),
        cape_last=last_valid('pe'), price_last=last_valid('px'),
        latest_dividend=latest['dv'], latest_dividend_month=latest['m'],
        latest_dividend_sp500=latest['px'], effective_count=len(valid))


def low_refs(valid):
    bym = {x['m']: x for x in valid}
    out = []
    for m, ev in LOW_REFS:
        x = bym.get(m)
        if not x:
            raise ValueError('low-ref month has no valid dividend: %s' % m)
        out.append(dict(month=m, event=ev, div_yield=x['y'],
                        dividend=x['dv'], sp500=round(x['px'], 4)))
    return out


def get_history():
    """主接口 → 备用接口 → 仓库内置快照。返回 (parse结果, 来源标记, 是否兜底)。"""
    for src, tag in ((DATAHUB, 'datahub'), (DATAHUB_RAW, 'github_raw')):
        try:
            h = parse_history(read_csv(curl(src)))
            return h, tag, False
        except Exception:
            continue
    h = parse_history(read_csv((D / 'data.csv').read_bytes()))
    return h, 'builtin_data_csv', True


def get_rates(prev):
    """名义 / 实际利率独立获取：先当前年再上一年；失败沿用上一版该源真实数据。"""
    now_year = datetime.date.today().year
    out, kept = {}, []
    prev_r = prev.get('rates', {}) if isinstance(prev, dict) else {}

    def fetch(kind):
        for y in (now_year, now_year - 1):
            try:
                txt = curl(treasury_url(kind, y), 60).decode('utf-8-sig', 'replace')
                rows = list(csv.DictReader(txt.splitlines()))
                if rows and 'Date' in rows[0]:
                    return rows[0]
            except Exception:
                continue
        return None

    nom, real = fetch('nom'), fetch('real')
    if nom is not None:
        y10, y30 = num(nom.get('10 Yr')), num(nom.get('30 Yr'))
        if y10 and y30:
            out['y10'], out['y30'] = y10, y30
            out['nominal_date'] = nom['Date']
    elif prev_r.get('y10') and prev_r.get('y30') and prev_r.get('nominal_date'):
        out['y10'], out['y30'] = prev_r['y10'], prev_r['y30']
        out['nominal_date'] = prev_r['nominal_date']
        kept.append('treasury_nominal')
    else:
        raise RuntimeError('treasury nominal 失败且无上一版有效数据')
    if real is not None:
        y10r = num(real.get('10 YR'))
        if y10r:
            out['y10_real'] = y10r
            out['real_date'] = real['Date']
    elif prev_r.get('y10_real') and prev_r.get('real_date'):
        out['y10_real'], out['real_date'] = prev_r['y10_real'], prev_r['real_date']
        kept.append('treasury_real')
    else:
        raise RuntimeError('treasury real 失败且无上一版有效数据')
    out['nominal_asof_kind'] = out.get('nominal_asof_kind', 'day')
    out['real_asof_kind'] = 'day'
    return out, kept


def build(prev=None, builtin_path=None):
    now = datetime.datetime.now().astimezone()
    h, csv_tag, fallback = get_history()
    series = [[x['m'], x['y']] for x in h['valid']]

    builtin = None
    if builtin_path and pathlib.Path(builtin_path).exists():
        try:
            builtin = json.loads(pathlib.Path(builtin_path).read_text(encoding='utf-8'))
        except Exception:
            builtin = None
    append, revised = [], []
    if builtin and builtin.get('months') and builtin.get('y'):
        bmap = dict(zip(builtin['months'], builtin['y']))
        b_end = builtin['months'][-1]
        for m, y in series:
            if m > b_end:
                append.append([m, y])
            elif m in bmap and abs(float(y) - float(bmap[m])) > 1e-9:
                revised.append([m, y])       # 已有月份被修订（Shiller 回填 Earnings/Dividend）
    rates, rates_kept = get_rates(prev)

    hist_stale = fallback      # 兜底内置快照 = 历史不是最新，标 stale，绝不冒充新数据
    return dict(
        schema='wb_us_div_data', ver=1,
        generated_at=now.isoformat(timespec='seconds'),
        note='公共股息率数据；不含任何个人持仓/资金/分享码/成交/网格；不可用于恢复',
        kept_sources=rates_kept,
        policy=dict(
            dividend_annualized='Dividend 已是年化分红点数，不得再乘 12',
            missing_months='分红缺失月份直接排除；当前估算向前寻找最新有效分红；不补零、不伪造',
            price_basis='历史股息率用月度 SP500；当前估算用最新标普500收盘价；低点参考为月度价格口径',
            percentile_method='严格小于当前估算股息率的有效记录占比',
            revision='append=内置基准末月后新增月份；revised=内置基准内被修订月份；前端合并后生效',
            no_personal_data=True,
            not_for_budget='股息率不参与建仓金额计算；不新增压力测试 / 收益回测'),
        source=dict(name='DataHub / Robert Shiller', url=DATAHUB, backup_url=DATAHUB_RAW,
                    price='复用现有腾讯 qt.gtimg.cn/q=usINX 行情接口',
                    rates_source='U.S. Department of the Treasury · Daily Treasury Par Yield Curve',
                    rates_note='实际利率为 Par Real Yield Curve 10 YR，非 FRED DFII10；名义为 10 Yr / 30 Yr',
                    history_source=csv_tag),
        dates=dict(history_start=h['start'], csv_last=h['csv_last'],
                   dividend_last=h['dividend_last'], earnings_last=h['earnings_last'],
                   cape_last=h['cape_last'], price_last=h['price_last']),
        latest_dividend=h['latest_dividend'], latest_dividend_month=h['latest_dividend_month'],
        latest_dividend_sp500=h['latest_dividend_sp500'],
        effective_count=h['effective_count'], excluded=h['excluded'],
        append=append,
        revised=revised,
        low_refs=low_refs(h['valid']),
        rates={k: rates[k] for k in ['y10', 'y30', 'y10_real', 'nominal_date', 'real_date',
                                     'nominal_asof_kind', 'real_asof_kind']},
        freshness=dict(
            rule='每个源独立记录 asof；失败保留上次有效值与真实日期并标 stale，绝不写当前时间',
            sources=dict(
                dividend=dict(asof=h['dividend_last'], asof_kind='month', stale=hist_stale),
                shiller_csv=dict(asof=h['csv_last'], asof_kind='month', stale=hist_stale),
                treasury_nominal=dict(asof=rates['nominal_date'], asof_kind='day',
                                      stale='treasury_nominal' in rates_kept),
                treasury_real=dict(asof=rates['real_date'], asof_kind='day',
                                   stale='treasury_real' in rates_kept))),
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=str(D / 'public' / 'us_div.json'))
    ap.add_argument('--builtin', default=str(D / 'div_builtin.json'),
                    help='前端内置基准（months/y），用于计算 append 与 revised')
    a = ap.parse_args()
    out = pathlib.Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    prev = None
    try:
        if out.exists():
            prev = json.loads(out.read_text(encoding='utf-8'))
    except Exception:
        prev = None
    try:
        data = build(prev, a.builtin)
        out_tmp = out.with_suffix('.json.tmp')
        out_tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
        out_tmp.replace(out)
        print('BUILD OK  generated_at=%s  dividend=%s(%s)  effective=%d  append=%d  revised=%d  rates=%s/%s/%s (%s)' % (
            data['generated_at'], data['latest_dividend'], data['latest_dividend_month'],
            data['effective_count'], len(data['append']), len(data['revised']),
            data['rates']['y10'], data['rates']['y30'], data['rates']['y10_real'],
            data['rates']['real_date']))
        d = data['dates']
        print('  DATES start=%s csv_last=%s dividend=%s earnings=%s cape=%s price=%s  history_source=%s' % (
            d['history_start'], d['csv_last'], d['dividend_last'], d['earnings_last'],
            d['cape_last'], d['price_last'], data['source']['history_source']))
        return 0
    except Exception as e:
        print('BUILD FAILED: %s' % e)
        print('  (保留上次有效产物，未写 0 值 / 未伪造日期)')
        return 3


if __name__ == '__main__':
    sys.exit(main())
