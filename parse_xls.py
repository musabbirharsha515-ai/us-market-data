import struct, pathlib, sys, json

def u16(b, o): return struct.unpack_from('<H', b, o)[0]
def u32(b, o): return struct.unpack_from('<I', b, o)[0]
def i32(b, o): return struct.unpack_from('<i', b, o)[0]
def f64(b, o): return struct.unpack_from('<d', b, o)[0]

class OLE:
    def __init__(self, data):
        self.d = data
        if data[:8] != bytes.fromhex('d0cf11e0a1b11ae1'):
            raise ValueError('not OLE2')
        self.ss = 1 << u16(data, 30)
        self.ms = 1 << u16(data, 32)
        nfat = u32(data, 44)
        self.firstdir = u32(data, 48)
        self.cutoff = u32(data, 56)
        self.firstmini = u32(data, 60)
        nmini = u32(data, 64)
        firstdifat = u32(data, 68)
        ndifat = u32(data, 72)
        difat = [u32(data, 76 + 4 * i) for i in range(109)]
        sid = firstdifat
        for _ in range(ndifat):
            if sid >= 0xFFFFFFFA: break
            sec = self.sector(sid)
            for i in range(self.ss // 4 - 1):
                v = u32(sec, 4 * i)
                if v < 0xFFFFFFFA: difat.append(v)
            sid = u32(sec, self.ss - 4)
        self.fat = []
        for s in difat[:nfat]:
            if s >= 0xFFFFFFFA: break
            sec = self.sector(s)
            self.fat += [u32(sec, 4 * i) for i in range(self.ss // 4)]
        # mini FAT
        self.minifat = []
        if self.firstmini < 0xFFFFFFFA:
            mb = b''.join(self.sector(s) for s in self.chain(self.firstmini))
            self.minifat = [u32(mb, 4 * i) for i in range(len(mb) // 4)]
        # directory
        db = b''.join(self.sector(s) for s in self.chain(self.firstdir))
        self.entries = []
        for o in range(0, len(db) - 127, 128):
            e = db[o:o + 128]
            nlen = u16(e, 64)
            name = e[:max(0, nlen - 2)].decode('utf-16-le', 'replace') if nlen >= 2 else ''
            typ = e[66]
            start = u32(e, 116)
            size = struct.unpack_from('<Q', e, 120)[0]
            self.entries.append(dict(name=name, typ=typ, start=start, size=size))
        root = self.entries[0]
        self.ministream = b''.join(self.sector(s) for s in self.chain(root['start']))[:root['size']]

    def sector(self, sid):
        off = (sid + 1) * self.ss
        return self.d[off:off + self.ss]

    def chain(self, start, limit=None):
        out, sid, seen = [], start, set()
        while sid < 0xFFFFFFFA and sid not in seen:
            seen.add(sid); out.append(sid)
            if sid >= len(self.fat): break
            sid = self.fat[sid]
            if limit and len(out) >= limit: break
        return out

    def stream(self, ent):
        if ent['size'] < self.cutoff and ent['name'] != 'Root Entry':
            out, sid, seen = b'', ent['start'], set()
            while sid < 0xFFFFFFFA and sid not in seen and sid < len(self.minifat):
                seen.add(sid)
                off = sid * self.ms
                out += self.ministream[off:off + self.ms]
                sid = self.minifat[sid]
            return out[:ent['size']]
        return b''.join(self.sector(s) for s in self.chain(ent['start']))[:ent['size']]

def rk_value(rk):
    mult = 0.01 if (rk & 0x02) else 1.0
    if rk & 0x01:
        v = rk >> 2
        if v & 0x20000000: v -= 0x40000000
        return v * mult
    hi = rk & 0xFFFFFFFC
    return struct.unpack('<d', struct.pack('<II', 0, hi))[0] * mult

def records(b, start=0):
    p, n = start, len(b)
    while p + 4 <= n:
        t, l = u16(b, p), u16(b, p + 2)
        d = b[p + 4:p + 4 + l]
        yield t, d, p
        p += 4 + l
        if t == 0x000A: break

def parse_workbook(wb):
    sheets = []
    for t, d, p in records(wb):
        if t == 0x0085:  # BOUNDSHEET
            off = u32(d, 0)
            nlen, flags = d[6], d[7]
            nm = d[8:8 + nlen]
            if flags & 1:
                name = nm.decode('utf-16-le', 'replace')
            else:
                name = nm.decode('latin-1', 'replace')
            sheets.append((off, name))
    out = {}
    for off, name in sheets:
        cells = {}
        maxr = maxc = 0
        for t, d, p in records(wb, off):
            if t == 0x0203 and len(d) >= 14:      # NUMBER
                r, c = u16(d, 0), u16(d, 2)
                cells[(r, c)] = f64(d, 6); maxr = max(maxr, r); maxc = max(maxc, c)
            elif t == 0x027E and len(d) >= 10:    # RK
                r, c = u16(d, 0), u16(d, 2)
                cells[(r, c)] = rk_value(u32(d, 6)); maxr = max(maxr, r); maxc = max(maxc, c)
            elif t == 0x00BD and len(d) >= 10:    # MULRK
                r, c1 = u16(d, 0), u16(d, 2)
                cnt = (len(d) - 6) // 6
                c2 = u16(d, len(d) - 2)
                for i in range(cnt):
                    xf = u16(d, 4 + 6 * i); rk = u32(d, 6 + 6 * i)
                    cells[(r, c1 + i)] = rk_value(rk); maxr = max(maxr, r); maxc = max(maxc, c1 + i)
            elif t == 0x0006 and len(d) >= 14:    # FORMULA cached number
                r, c = u16(d, 0), u16(d, 2)
                if u16(d, 6) != 0xFFFF:
                    cells[(r, c)] = f64(d, 6); maxr = max(maxr, r); maxc = max(maxc, c)
        out[name] = dict(cells=cells, maxr=maxr, maxc=maxc)
    return out

def validate_ole(ole, wb_bytes):
    """OLE2 / BIFF8 结构完整性校验。errors 非空 => 拒绝该 xls。"""
    import math
    errors, warnings, checks = [], [], []
    def ck(name, ok, detail=''):
        checks.append(dict(name=name, ok=bool(ok), detail=str(detail)))
        if not ok: errors.append(name + ((': ' + str(detail)) if detail else ''))
    ck('ole2_magic', ole.d[:8] == bytes.fromhex('d0cf11e0a1b11ae1'), 'D0CF11E0A1B11AE1')
    ck('sector_size', ole.ss in (512, 4096), ole.ss)
    ck('mini_sector_size', ole.ms in (16, 32, 64, 128), ole.ms)
    ck('fat_not_empty', len(ole.fat) > 0, len(ole.fat))
    ck('entries_present', len(ole.entries) > 0, len(ole.entries))
    ck('workbook_bytes', wb_bytes and len(wb_bytes) >= 10000, len(wb_bytes or b''))
    if len(ole.fat) and len(wb_bytes or b'') > 0:
        ck('fat_chain_bounded', len(ole.chain(ole.firstdir)) < len(ole.fat) + 2, 'directory chain terminates')
    return dict(checks=checks, errors=errors, warnings=warnings,
                workbook_bytes=len(wb_bytes or b''), sectors=len(ole.fat))

def validate_series(rows, sheet=None):
    """官方月度 CAPE 序列的数据完整性与异常值校验（正式生成器的准入闸门）。

    rows: [{date:'YYYY-MM', cape, price, earnings, cpi}, ...]
    errors 非空 => 生成器必须拒绝本次数据、保留上次有效产物，绝不写 0 值/虚构值。
    """
    import math, datetime, re
    errors, warnings, checks = [], [], []
    def ck(name, ok, detail=''):
        checks.append(dict(name=name, ok=bool(ok), detail=str(detail)))
        if not ok: errors.append(name + ((': ' + str(detail)) if detail else ''))

    def fin(v):
        return isinstance(v, (int, float)) and math.isfinite(v)

    ck('rows_count', len(rows) >= 100, len(rows))
    if not rows:
        return dict(checks=checks, errors=errors, warnings=warnings, summary={})
    dates = [r['date'] for r in rows]
    ck('date_format', all(re.fullmatch(r'\d{4}-\d{2}', d) for d in dates), 'YYYY-MM')
    ck('date_strictly_increasing', all(a < b for a, b in zip(dates, dates[1:])), 'no duplicates / no rollback')
    # 月份必须连续（Shiller 是连续月度序列）
    def ym(d):
        y, m = int(d[:4]), int(d[5:7]); return y * 12 + m
    gaps = [(dates[i - 1], dates[i]) for i in range(1, len(dates)) if ym(dates[i]) - ym(dates[i - 1]) != 1]
    ck('months_contiguous', not gaps, ('gaps=' + str(gaps[:5])) if gaps else '0 gaps')
    ck('not_stale', dates[-1] >= '2020-01', 'last=' + dates[-1])
    ck('not_future', dates[-1] <= datetime.date.today().strftime('%Y-%m'), 'last=' + dates[-1])

    capes = [r['cape'] for r in rows]
    ck('cape_all_finite_positive', all(fin(c) and 0 < c < 200 for c in capes),
       'min=%s max=%s' % (min(capes), max(capes)))
    ck('cape_tail_complete', all(fin(c) and c > 0 for c in capes[-12:]), 'last 12 months non-empty')
    # 异常值：相邻月跳变过大只告警（1929/2000/2008 确有真实剧变），但整体比例异常则拒绝
    jumps = [(dates[i], round(capes[i] / capes[i - 1] - 1, 3))
             for i in range(1, len(capes)) if capes[i - 1] and abs(capes[i] / capes[i - 1] - 1) > 0.5]
    if jumps: warnings.append(f'相邻月 CAPE 跳变>50% 共 {len(jumps)} 处（历史真实剧变需人工留意）: {jumps[:5]}')
    if len(jumps) > len(capes) * 0.05: errors.append('adjacent_jump_ratio_too_high: %d/%d' % (len(jumps), len(capes)))

    # price 列在 Shiller 早期大多是低价指数点位、且部分月份留空；
    # 真正用于日度估算的是「最近月份必须有有效价格」，故按尾部窗口校验而非全序列比例。
    tail = rows[-60:]
    price_tail = [r.get('price') for r in tail if fin(r.get('price')) and 0 < r['price'] < 200000]
    ck('col_price_recent_valid', len(price_tail) >= 12, '%d/60 valid (need >=12)' % len(price_tail))
    for col, lo, hi, minratio in (('earnings', 0, 100000, .5), ('cpi', 0, 100000, .5)):
        vals = [r.get(col) for r in rows]
        good = [v for v in vals if fin(v) and lo < v < hi]
        ck('col_' + col + '_coverage', len(good) >= len(rows) * minratio,
           '%d/%d valid' % (len(good), len(rows)))
        if len(good) < len(rows): warnings.append('%s 列有 %d 个月缺失（早期数据常见）' % (col, len(rows) - len(good)))
    all_price = [r.get('price') for r in rows if fin(r.get('price'))]
    ck('col_price_range', all(0 < v < 200000 for v in all_price),
       '%d parsed prices all within (0,200000)' % len(all_price))

    if sheet:
        ck('sheet_cells', len(sheet.get('cells', {})) >= 1000, len(sheet.get('cells', {})))
        ck('sheet_maxrow', sheet.get('maxr', 0) >= 100, sheet.get('maxr', 0))

    summary = dict(rows=len(rows), first=dates[0], last=dates[-1],
                   cape_min=round(min(capes), 4), cape_max=round(max(capes), 4),
                   cape_last=round(capes[-1], 4), gaps=len(gaps), jumps=len(jumps),
                   price_valid=sum(1 for r in rows if fin(r.get('price')) and 0 < r['price'] < 200000))
    return dict(checks=checks, errors=errors, warnings=warnings, summary=summary)

def main(path):
    data = pathlib.Path(path).read_bytes()
    ole = OLE(data)
    print('OLE2 OK  sector=%d mini=%d  entries=%s' % (ole.ss, ole.ms,
          [e['name'] for e in ole.entries[:12]]))
    wbe = next((e for e in ole.entries if e['name'] in ('Workbook', 'Book')), None)
    if not wbe:
        print('NO WORKBOOK STREAM'); return
    wb = ole.stream(wbe)
    print('Workbook stream bytes:', len(wb))
    sh = parse_workbook(wb)
    for name, s in sh.items():
        print('SHEET %-24s cells=%d maxrow=%d maxcol=%d' % (name, len(s['cells']), s['maxr'], s['maxc']))
    target = next((n for n in sh if n.lower() == 'data'), None)
    if not target:
        print('NO DATA SHEET'); return
    s = sh[target]; cells = s['cells']
    rows = []
    for r in range(0, min(s['maxr'], 2000) + 1):
        row = [cells.get((r, c)) for c in range(0, min(s['maxc'], 30) + 1)]
        if any(v is not None for v in row): rows.append((r, row))
    print('\n=== FIRST 12 NONEMPTY ROWS ===')
    for r, row in rows[:12]:
        print(r, [round(v, 4) if isinstance(v, float) else v for v in row[:22]])
    print('\n=== LAST 16 NONEMPTY ROWS ===')
    for r, row in rows[-16:]:
        print(r, [round(v, 4) if isinstance(v, float) else v for v in row[:22]])
    # 导出为 CSV 便于后续计算（仅数值）
    out = pathlib.Path(str(path) + '.numeric.csv')
    with out.open('w', encoding='utf-8') as f:
        for r, row in rows:
            f.write(str(r) + ',' + ','.join('' if v is None else repr(v) for v in row) + '\n')
    print('\nWROTE', out, 'rows=', len(rows))

if __name__ == '__main__':
    main(sys.argv[1])
