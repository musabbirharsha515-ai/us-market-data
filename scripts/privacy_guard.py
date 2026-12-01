"""仓库隐私守卫：确保公共数据仓库里没有任何个人投资数据。

扫描：① public/*.json 的键与值；② 仓库里不应出现的个人数据文件类型。
用法： python scripts/privacy_guard.py .
"""
import json, pathlib, sys

FORBIDDEN_KEYS = {'wb_fund_v1', 'wb_grid_v1', 'wb_shares_v1', 'wb_hold_custom_v1',
                  'sharecode', 'fund', 'grids', 'cash', 'snap', 'long', 'realized',
                  'cashLedger', 'holdCustom', 'portfolio', 'log', 'dividends', 'transfers'}
FORBIDDEN_VALUES = ('GDSW6YPXVP', 'wb_fund_v1', 'wb_grid_v1', 'wb_shares_v1')
BANNED_FILE_SUFFIX = ('.xls', '.xlsx', '.bk', '.bak', '.zip', '.db', '.sqlite')


def main(root):
    root = pathlib.Path(root)
    errs = []
    data_files = sorted((root / 'public').glob('*.json'))
    if not data_files: errs.append('public/*.json missing')
    for p in data_files:
        raw = p.read_text('utf-8')
        d = json.loads(raw)
        keys = set()
        def walk(o):
            if isinstance(o, dict):
                for k, v in o.items(): keys.add(k); walk(v)
            elif isinstance(o, list):
                for v in o: walk(v)
        walk(d)
        hit = sorted(keys & FORBIDDEN_KEYS)
        if hit: errs.append('%s contains personal keys: %s' % (p.name, hit))
        for v in FORBIDDEN_VALUES:
            if v in raw: errs.append('%s contains forbidden value: %s' % (p.name, v))
        print('  scanned %-24s keys=%-3d bytes=%d  OK' % (p.name, len(keys), p.stat().st_size))
    # 仓库内不得夹带个人数据文件（脚本源码 / workflow / README / 产物以外）
    for p in root.rglob('*'):
        if not p.is_file() or '.git' in p.parts: continue
        if p.suffix.lower() in BANNED_FILE_SUFFIX:
            errs.append('personal-data-like file present: ' + str(p.relative_to(root)))
    print('\nPRIVACY GUARD: %d file(s) checked, %d violation(s)' % (len(data_files), len(errs)))
    for e in errs: print('  VIOLATION', e)
    return 1 if errs else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else '.'))
