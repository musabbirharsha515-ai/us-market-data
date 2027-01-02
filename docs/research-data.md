# Public research data V1

This directory's `research_build.py` generates two independent public-only snapshots:
- `public/cn_dividend.json`: CSI calculation-share-capital D/P2 and PE2, CSI price closes and CSI total return closes (code checked), complete constituent weight snapshots. Official indicator XLS rolls ~20 trading days; append verified actual rows by observation date, no forward-filling. CSI performance endpoint / index code / startDate / endDate. Initial verified long histories: from 2017 for H20955/H20269/H00300, from 2022 for H00922 (earlier years incomplete). Max drawdown must not span a material data gap. Price and dividend yield date must match for point sensitivity.
- `public/us_bond.json`: U.S. Treasury official nominal daily par yield 2/5/7/10/30Y and real 10Y, FRED DEXCHUS (Federal Reserve H.10 New York reference rate, not live FX), 100050 A-share-class NAV from Fullgoal public site. Duration 6.8 is a reported portfolio fact dated 2026-09-30, to be reviewed on next report rather than estimated daily. Daily NAV has its own availability date and cumulative NAV is not a reinvested return series.

All source structures are independently validated. Data source failures retain last valid rows and mark stale; malformed new source rows never replace the previous valid archive. Generated date is not market asof. No invented or interpolated observations. Historical backfill is a separate deliberate operation where source coverage is verified (avoid repeated large downloads); normal refresh fetches current indicator window and recent overlapping performance window, full Treasury latest calendar year, FX, official NAV, weights. First build uses available history and validates complete primary sources; if unavailable, retains seeded last valid artifact.

Run `python -m pip install xlrd==2.0.1` then `python research_build.py`. Existing workflows' original CAPE / dividend steps stay unchanged; public research step is optional and may fail without preventing original data build/validation. Existing privacy guard scans all public JSON before publishing. Update data in commit + deploy the same `public` folder. No private settings, holdings, account balances, broker records or share tokens in the snapshots. For fund-specific features, personal data must remain local to the app, never sent here.

Sources:
- CSI indicator: https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/indicator/930955indicator.xls
- CSI constituent weights: https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/closeweight/H30269closeweight.xls
- CSI performance: https://www.csindex.com.cn/csindex-home/perf/index-perf
- Treasury: https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rate-archives
- FRED: https://fred.stlouisfed.org/series/DEXCHUS
- Fullgoal: https://wap.fullgoal.com.cn/fundDetail/100050/index.html
