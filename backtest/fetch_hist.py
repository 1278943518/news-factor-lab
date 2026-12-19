"""历史扩展：把回测数据往前补到 2014-06-01（日K 后复权、公告全历史），用于「以往年度」验证。

- 日K：腾讯 fqkline 分段（每段 <=2 年，避免 640 根上限），hfq 后复权（前复权对高分红股 2015 年前为负值），
  按最新一日与库内 qfq 收盘对齐缩放，保证与现有 bars 同一价格坐标系；replace 全量 bars。
- 指数 sh000300：同样分段，原样（不复权）。
- 公告：东财 np-anotice-stock 深翻页，since=2014-06-01，replace 各股全部公告。
- 幂等：重复运行会覆盖同一批 rows。

用法：python backtest/fetch_hist.py [--skip-kline] [--skip-ann] [--workers 8] [--only 600519,000001]
"""
import argparse
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from wb import collect as C  # noqa: E402

DB = ROOT / "data" / "bt.sqlite"
KSTART = "2014-06-01"
ANN_SINCE = "2014-06-01"
WINDOWS = [
    ("2014-06-01", "2016-05-31"),
    ("2016-06-01", "2018-05-31"),
    ("2018-06-01", "2020-05-31"),
    ("2020-06-01", "2022-05-31"),
    ("2022-06-01", "2024-05-31"),
    ("2024-06-01", "2026-12-31"),
]
TX = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={ts},day,{a},{b},640,{fq}"


def get_json(url, ref="https://gu.qq.com/", retries=3, timeout=15):
    last = None
    for k in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                                                       "Referer": ref})
            return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.8 * (k + 1))
    raise last


def tx_segment(ts, a, b, fq):
    d = get_json(TX.format(ts=ts, a=a, b=b, fq=fq))
    node = ((d.get("data") or {}).get(ts)) or {}
    rows = node.get(f"{fq}day") or node.get("day") or []
    out = []
    for r in rows:
        if not isinstance(r, list) or len(r) < 6:
            continue
        try:
            out.append((str(r[0])[:10], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])))
        except (TypeError, ValueError):
            continue
    return out


def fetch_kline_all(ts, fq):
    rows = {}
    for a, b in WINDOWS:
        for k in range(3):
            try:
                seg = tx_segment(ts, a, b, fq)
                break
            except Exception:  # noqa: BLE001
                seg = []
                time.sleep(0.7 * (k + 1))
        for x in seg:
            rows[x[0]] = x
        time.sleep(0.12)
    return [rows[k] for k in sorted(rows)]


def fetch_ann_pages(sym, since=ANN_SINCE, max_pages=90):
    out = []
    for p in range(1, max_pages + 1):
        url = C.ANN_API + "?" + urllib.parse.urlencode({
            "sr": -1, "page_size": 100, "page_index": p, "ann_type": "A",
            "client_source": "web", "stock_list": sym,
        })
        d = get_json(url, ref="https://data.eastmoney.com/", retries=4, timeout=20)
        time.sleep(0.2)
        rows = ((d.get("data") or {}).get("list")) or []
        if not rows:
            break
        oldest = ""
        for a in rows:
            art = str(a.get("art_code") or "").strip()
            title = C.clean(a.get("title"))
            date = str(a.get("notice_date") or "")[:10]
            if not art or not title or not date:
                continue
            oldest = oldest or date
            if date < oldest:
                oldest = date
            disp = str(a.get("display_time") or "")
            m = re.search(r"(\d{2}:\d{2}:\d{2})", disp)
            published = f"{date} {m.group(1) if m else '08:00:00'}"
            out.append((sym, art, published, title,
                        f"https://data.eastmoney.com/notices/detail/{sym}/{art}.html"))
        if oldest and oldest < since:
            break
        if len(rows) < 100:
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-kline", action="store_true")
    ap.add_argument("--skip-ann", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    c = sqlite3.connect(DB, timeout=60)
    t0 = time.time()
    uni = [dict(zip(["symbol", "name", "industry", "tsymbol"],
                    r)) for r in c.execute("select symbol,name,industry,tsymbol from universe order by symbol")]
    if args.only:
        keep = set(args.only.split(","))
        uni = [u for u in uni if u["symbol"] in keep]

    if not args.skip_kline:
        old_last = {}
        for sym, cl in c.execute("select symbol, close from bars where symbol!='sh000300' and date="
                                 "(select max(date) from bars b2 where b2.symbol=bars.symbol)"):
            old_last[sym] = cl

        def job_k(r):
            try:
                rows = fetch_kline_all(r["tsymbol"], "hfq")
                if not rows:
                    return r["symbol"], "EMPTY", 0
                s = 1.0
                if r["symbol"] in old_last and rows[-1][2] > 0:
                    s = old_last[r["symbol"]] / rows[-1][2]
                return r["symbol"], [(r["symbol"], d, o * s, cl * s, h * s, lo * s, v)
                                     for d, o, cl, h, lo, v in rows], s
            except Exception as e:  # noqa: BLE001
                return r["symbol"], f"ERR {type(e).__name__}: {e}", 0

        ok = bad = tot = 0
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(job_k, r) for r in uni]
            for i, f in enumerate(as_completed(futs), 1):
                sym, rows, s = f.result()
                if isinstance(rows, str):
                    bad += 1
                    if bad <= 10:
                        print(f"  [kline err] {sym} {rows[:80]}", flush=True)
                else:
                    # 保留库内更早的（若有）以外：整股替换为本脚本抓到的完整区间
                    c.execute("delete from bars where symbol=?", (sym,))
                    c.executemany("insert or replace into bars values(?,?,?,?,?,?,?)", rows)
                    ok += 1
                    tot += len(rows)
                if i % 50 == 0:
                    c.commit()
                    print(f"  kline {i}/{len(uni)} ok={ok} bad={bad} rows={tot} ({time.time()-t0:.0f}s)", flush=True)
        c.commit()
        # 指数
        try:
            irows = fetch_kline_all("sh000300", "qfq")
            c.execute("delete from bars where symbol='sh000300'")
            c.executemany("insert or replace into bars values(?,?,?,?,?,?,?)",
                          [("sh000300", d, o, cl, h, lo, v) for d, o, cl, h, lo, v in irows])
            c.commit()
            print(f"index rows={len(irows)} first={irows[0][0] if irows else None} last={irows[-1][0] if irows else None}", flush=True)
        except Exception as e:  # noqa: BLE001
            print("  [index err]", e, flush=True)
        print(f"kline done ok={ok} bad={bad} rows={tot} ({time.time()-t0:.0f}s)", flush=True)

    if not args.skip_ann:
        def job_a(r):
            try:
                return r["symbol"], fetch_ann_pages(r["symbol"])
            except Exception as e:  # noqa: BLE001
                return r["symbol"], f"ERR {type(e).__name__}: {e}"

        ok = bad = tot = 0
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(job_a, r) for r in uni]
            for i, f in enumerate(as_completed(futs), 1):
                sym, rows = f.result()
                if isinstance(rows, str):
                    bad += 1
                    if bad <= 10:
                        print(f"  [ann err] {sym} {rows[:80]}", flush=True)
                else:
                    c.execute("delete from anns where symbol=?", (sym,))
                    c.executemany("insert or replace into anns values(?,?,?,?,?)", rows)
                    ok += 1
                    tot += len(rows)
                if i % 25 == 0:
                    c.commit()
                    print(f"  ann {i}/{len(uni)} ok={ok} bad={bad} rows={tot} ({time.time()-t0:.0f}s)", flush=True)
        c.commit()
        print(f"ann done ok={ok} bad={bad} rows={tot} ({time.time()-t0:.0f}s)", flush=True)

    for t in ["bars", "anns"]:
        print(t, c.execute(f"select count(*) from {t}").fetchone()[0])
    print("bars range", c.execute("select min(date), max(date) from bars where symbol!='sh000300'").fetchone())
    print("anns range", c.execute("select min(published), max(published) from anns").fetchone())
    c.execute("insert or replace into meta values('hist_fetched_at', ?)", (time.strftime("%Y-%m-%d %H:%M:%S"),))
    c.commit()


if __name__ == "__main__":
    main()
