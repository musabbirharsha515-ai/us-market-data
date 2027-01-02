"""Public-data builder: CSI official D/P2 + price/TR series, Treasury par yields,
and the public official NAV of 100050. Each source is independently validated.
No account inputs; no fabricated or forward-filled observations.
"""
from __future__ import annotations
import argparse, csv, datetime as dt, html, io, json, math, pathlib, re, sys, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

CSI = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
XLS = "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/indicator/{}indicator.xls"
WEIGHTS = "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/closeweight/{}closeweight.xls"
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{}/all?type={}&field_tdr_date_value={}&page&_format=csv"
FX = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXCHUS&cosd=2017-01-01"
NAV = "https://wap.fullgoal.com.cn/fundDetail/100050/index.html"
REPORT = "https://www.fullgoal.com.cn/fundDetail/100050/index.html"
INDEXES = {"930955": "H20955", "H30269": "H20269", "000922": "H00922"}
TR_CODES = (*INDEXES.values(), "H00300")
RATE_COLS = ("2 Yr", "5 Yr", "7 Yr", "10 Yr", "30 Yr")
TODAY = dt.datetime.now(dt.timezone.utc).date()
START = dt.date(2017,1,1)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent":"Mozilla/5.0", "Referer":"https://www.csindex.com.cn/" if "csindex.com.cn" in url else url})
    with urllib.request.urlopen(req, timeout=40) as r:
        b = r.read(8_000_001)
    if not b or len(b)>8_000_000: raise ValueError("empty/oversized response")
    return b


def date(s):
    s = str(s)
    if re.fullmatch(r"\d{8}",s): d = dt.datetime.strptime(s,"%Y%m%d").date()
    elif "/" in s: d = dt.datetime.strptime(s,"%m/%d/%Y").date()
    else: d = dt.date.fromisoformat(s)
    if d < START or d > TODAY: raise ValueError("unexpected date "+s)
    return d.isoformat()


def number(x, lo, hi):
    if isinstance(x, bool): raise ValueError("boolean value")
    v=float(x)
    if not math.isfinite(v) or not lo<=v<=hi: raise ValueError("out-of-range number")
    return v


def rows_checked(rows, minimum=1):
    rows=sorted(rows)
    if len(rows)<minimum or len({r[0] for r in rows})!=len(rows):
        raise ValueError("too few rows or duplicate dates")
    return rows


def parse_indicator(raw, code):
    import xlrd
    if raw[:8]!=bytes.fromhex("d0cf11e0a1b11ae1"): raise ValueError("not official XLS/OLE")
    sh=xlrd.open_workbook(file_contents=raw).sheet_by_index(0)
    hdr=[str(x) for x in sh.row_values(0)]
    if sh.ncols!=10 or 'P/E2' not in hdr[7] or 'D/P2' not in hdr[9] or '计算用股本' not in hdr[7] or '计算用股本' not in hdr[9]:
        raise ValueError("CSI indicator columns changed")
    out=[]
    for i in range(1,sh.nrows):
        r=sh.row_values(i)
        if str(r[1])!=code: raise ValueError("mismatched index code")
        out.append([date(r[0]),number(r[9],0,30),number(r[7],-1000,1000)])
    return rows_checked(out,10)


def parse_weights(raw,code):
    import xlrd
    if raw[:8]!=bytes.fromhex("d0cf11e0a1b11ae1"): raise ValueError("not official XLS/OLE")
    sh=xlrd.open_workbook(file_contents=raw).sheet_by_index(0)
    hdr=[str(x) for x in sh.row_values(0)]
    if sh.ncols!=10 or "Constituent Code" not in hdr[4] or "权重(%)" not in hdr[9]: raise ValueError("CSI weight columns changed")
    n=50 if code=="H30269" else 100
    if sh.nrows!=n+1: raise ValueError("unexpected number of constituents")
    out=[];dates=set()
    for i in range(1,sh.nrows):
        r=sh.row_values(i)
        if str(r[1])!=code or not re.fullmatch(r"\d{6}",str(r[4])): raise ValueError("wrong index/stock code")
        dates.add(date(r[0]))
        out.append([str(r[4]),number(r[9],0,100)])
    if len(dates)!=1 or len({r[0] for r in out})!=n or abs(sum(r[1] for r in out)-100)>0.6: raise ValueError("invalid constituents coverage")
    return {"asof":dates.pop(),"rows":sorted(out),"stale":False}


def safe_weights(old,code):
    try:
        a=parse_weights(fetch(WEIGHTS.format(code)),code)
        if old and old.get("asof") and a["asof"]<old["asof"]: raise ValueError("older constituents snapshot")
        return a
    except Exception as e:
        print("weights",code,e,file=sys.stderr)
        return {**(old or {"asof":None,"rows":[]}),"stale":True}

def parse_perf(raw, code):
    d=json.loads(raw)
    if isinstance(d,dict):
        if str(d.get("code"))!="200": raise ValueError("CSI response error")
        d=d.get("data")
    if not isinstance(d,list): raise ValueError("not rows")
    out=[]
    for r in d:
        if r.get("indexCode")!=code: raise ValueError("mismatched performance code")
        if code in TR_CODES and "全收益" not in r.get("indexNameCnAll",""): raise ValueError("not total return index")
        if code in INDEXES and "全收益" in r.get("indexNameCnAll",""): raise ValueError("not price index")
        out.append([date(r["tradeDate"]),number(r["close"],0.01,1_000_000)])
    out=rows_checked(out,10)
    return out


def parse_rates(raw, real=False):
    r=csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    cols=("10 YR",) if real else RATE_COLS
    if not set(("Date",*cols)).issubset(r.fieldnames or []): raise ValueError("Treasury fields changed")
    out=[]
    for row in r:
        try: vals=[number(row[c],-10,30) for c in cols]
        except (ValueError,TypeError):
            # Explicit missing observations are excluded; never fill or invent them.
            if all(row.get(c) in ("",None,"N/A") for c in cols): continue
            raise
        out.append([date(row["Date"]),*vals])
    return rows_checked(out,1)


def parse_fx(raw):
    reader=csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if not {"observation_date","DEXCHUS"}.issubset(reader.fieldnames or []): raise ValueError("FRED DEXCHUS columns changed")
    out=[]
    for r in reader:
        if r["DEXCHUS"] in ("",".","N/A"): continue
        out.append([date(r["observation_date"]),number(r["DEXCHUS"],3,20)])
    return rows_checked(out,10)


def parse_nav(raw):
    s=html.unescape(re.sub(r"<[^>]*>"," ",raw.decode("utf-8")))
    s=re.sub(r"\s+"," ",s)
    if "富国全球债券" not in s or "人民币A" not in s or "100050" not in s: raise ValueError("fund code/label not confirmed")
    m=re.search(r"单位净值\s*\((\d{4}-\d{2}-\d{2})\)\s*([\d.]+)\s*累计净值\s*([\d.]+)",s)
    if not m: raise ValueError("official NAV format changed")
    return [[date(m[1]),number(m[2],0.001,100),number(m[3],0.001,100)]]


def source(rows, old=None, *, error=False):
    return {"rows":rows, "asof":rows[-1][0] if rows else None, "stale":bool(error)}


def merge(old,fresh):
    """Do not let a stale/short response roll back the archive."""
    if not fresh: raise ValueError("no new observations")
    if old and fresh[-1][0]<old[-1][0]: raise ValueError("older source response")
    vals={r[0]:r for r in old}
    vals.update({r[0]:r for r in fresh})
    return rows_checked(vals.values())


def read_old(path,schema):
    if not path.exists(): return {}
    d=json.loads(path.read_text())
    if d.get("schema")!=schema or d.get("ver")!=1: raise ValueError("invalid previous artifact")
    return d


def write_atomic(path,d):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d,ensure_ascii=False,separators=(",",":"),allow_nan=False)+"\n",encoding="utf-8")
    tmp.replace(path)


def safe(old, fn, label):
    oldrows=old.get("rows",[]) if old else []
    try:
        fresh=fn()
        if not oldrows and not fresh: raise ValueError("empty")
        return source(merge(oldrows,fresh))
    except Exception as e:
        print(f"source {label} unavailable: {e}",file=sys.stderr)
        return source(oldrows,error=True)


def perf(code,old):
    # First run obtains 2017 onward; then only re-fetch recent ~45 days for corrections.
    start=START if not old.get("rows") else max(START,dt.date.fromisoformat(old["rows"][-1][0])-dt.timedelta(days=45))
    def window(a,b):
        url=CSI+"?"+urllib.parse.urlencode({"indexCode":code,"startDate":a.strftime("%Y%m%d"),"endDate":b.strftime("%Y%m%d")})
        return parse_perf(fetch(url),code)
    if (TODAY-start).days>1500:
        # Initial backfill. If a long request fails, still refresh the recent official window;
        # coverage remains explicit, and the next job can retry backfill.
        cut=dt.date(2022,1,1)
        try: return rows_checked(window(start,cut-dt.timedelta(days=1))+window(cut,TODAY),10)
        except Exception as e:
            print("backfill",code,e,file=sys.stderr)
            recent=max(START,dt.date.fromisoformat(old["rows"][-1][0])-dt.timedelta(days=45)) if old.get("rows") else (TODAY-dt.timedelta(days=400))
            return window(recent,TODAY)
    return window(start,TODAY)


def build_div(path):
    old=read_old(path,"cn_dividend")
    out={"schema":"cn_dividend","ver":1,"generated_at":dt.datetime.now(dt.timezone.utc).isoformat(),
         "indicators":{},"prices":{},"total_return":{},"weights":{}}
    jobs=[]
    for c in INDEXES:
        jobs.append(("indicators",c,lambda c=c:parse_indicator(fetch(XLS.format(c)),c)))
    for group,codes in [("prices",INDEXES),("total_return",TR_CODES)]:
        for c in codes:
            jobs.append((group,c,lambda group=group,c=c:perf(c,old.get(group,{}).get(c,{}))))
    def one(job):
        group,c,fn=job
        return group,c,safe(old.get(group,{}).get(c,{}),fn,c)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for group,c,result in pool.map(one,jobs):
            out[group][c]=result
    if not all(out["indicators"][c]["rows"] for c in INDEXES):
        print("No complete valid initial indicator snapshot; leave previous file untouched.",file=sys.stderr)
        return False
    if not all(out["total_return"][c]["rows"] for c in TR_CODES):
        print("No complete valid initial total-return snapshot; leave previous file untouched.",file=sys.stderr)
        return False
    with ThreadPoolExecutor(max_workers=3) as pool:
        for c, result in zip(INDEXES,pool.map(lambda c:safe_weights(old.get("weights",{}).get(c),c),INDEXES)):
            out["weights"][c]=result
    write_atomic(path,out)
    return True


def year_rates(y,real):
    typ="daily_treasury_real_yield_curve" if real else "daily_treasury_yield_curve"
    return parse_rates(fetch(TREASURY.format(y,typ,y)),real)


def rate_history(old,real):
    # History is not reconstructed: each calendar year is an official separate response.
    years=range(START.year,TODAY.year+1) if not old.get("rows") else range(max(START.year,int(old["rows"][-1][0][:4])),TODAY.year+1)
    def one(y):
        try:return year_rates(y,real)
        except Exception as e:
            print("Treasury",y,"real" if real else "nominal",e,file=sys.stderr)
            if y<TODAY.year: raise
            return []  # holiday / before first observation of new calendar year
    with ThreadPoolExecutor(max_workers=4) as pool:
        a=[r for rr in pool.map(one,years) for r in rr]
    return rows_checked(a,1)


def build_bond(path):
    old=read_old(path,"us_bond")
    out={"schema":"us_bond","ver":1,"generated_at":dt.datetime.now(dt.timezone.utc).isoformat()}
    for name,real in [("nominal",False),("real",True)]:
        prior=old.get(name,{})
        out[name]=safe(prior,lambda:rate_history(prior,real),name)
    out["nav"]=safe(old.get("nav",{}),lambda:parse_nav(fetch(NAV)),"100050 NAV")
    out["fx"]=safe(old.get("fx",{}),lambda:parse_fx(fetch(FX)),"FRED DEXCHUS")
    # Public, dated report fact, not a continuously estimated duration.
    out["duration"]={"years":6.8,"asof":"2026-09-30","kind":"reported portfolio duration",
                     "source":REPORT}
    if not all(out[x]["rows"] for x in ("nominal","real","nav")):
        print("No complete valid initial bond snapshot; leave previous file untouched.",file=sys.stderr)
        return False
    write_atomic(path,out)
    return True


def main():
    p=argparse.ArgumentParser();p.add_argument("--out-dir",type=pathlib.Path,default=pathlib.Path("public"));p.add_argument("--only",choices=("div","bond","both"),default="both");a=p.parse_args()
    okay=True
    if a.only in ("div","both"):
        try: okay=build_div(a.out_dir/"cn_dividend.json") and okay
        except Exception as e: print("Dividend build failed:",e,file=sys.stderr);okay=False
    if a.only in ("bond","both"):
        try: okay=build_bond(a.out_dir/"us_bond.json") and okay
        except Exception as e: print("Bond build failed:",e,file=sys.stderr);okay=False
    return 0 if okay else 1

if __name__=="__main__":raise SystemExit(main())
