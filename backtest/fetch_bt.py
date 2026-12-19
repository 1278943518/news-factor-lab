"""历史数据采集（回测用）：成分股 + 600 根日K + 2024-06-01 至今全部公告。

落到 data/bt.sqlite，可重复运行（幂等覆盖）。
用法：python backtest/fetch_bt.py [--skip-kline] [--skip-ann] [--skip-universe]
"""
import argparse
import json
import sqlite3
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wb import collect as C  # noqa: E402
from wb.net import get_json  # noqa: E402

DB = ROOT / "data" / "bt.sqlite"
ANN_SINCE = "2024-06-01"
KLINE_BARS = 600

SCHEMA = """
CREATE TABLE IF NOT EXISTS universe(symbol TEXT PRIMARY KEY, name TEXT, industry TEXT, tsymbol TEXT);
CREATE TABLE IF NOT EXISTS bars(symbol TEXT, date TEXT, open REAL, close REAL, high REAL, low REAL, vol REAL,
  PRIMARY KEY(symbol, date));
CREATE TABLE IF NOT EXISTS anns(symbol TEXT, art_code TEXT, published TEXT, title TEXT, url TEXT,
  PRIMARY KEY(symbol, art_code));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


def conn():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.executescript(SCHEMA)
    return c


def fetch_ann_pages(sym, since=ANN_SINCE, max_pages=30):
    out = []
    for p in range(1, max_pages + 1):
        url = C.ANN_API + "?" + urllib.parse.urlencode({
            "sr": -1, "page_size": 100, "page_index": p, "ann_type": "A",
            "client_source": "web", "stock_list": sym,
        })
        d = get_json(url, retries=4, timeout=20, backoff=1.6)
        time.sleep(0.25)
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
            oldest = date
            disp = str(a.get("display_time") or "")
            disp = disp if len(disp) >= 19 else ""
            import re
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
    ap.add_argument("--skip-universe", action="store_true")
    ap.add_argument("--skip-kline", action="store_true")
    ap.add_argument("--skip-ann", action="store_true")
    ap.add_argument("--only-missing", action="store_true", help="只补抓公告为空的股票")
    ap.add_argument("--ann-workers", type=int, default=8)
    args = ap.parse_args()
    c = conn()
    t0 = time.time()

    # 1) 成分股
    if not args.skip_universe or c.execute("select count(*) from universe").fetchone()[0] == 0:
        rows = C.fetch_universe()
        c.execute("delete from universe")
        c.executemany("insert or replace into universe(symbol,name,industry,tsymbol) values(?,?,?,?)",
                      [(r["symbol"], r["name"], r.get("industry") or "", r["tsymbol"]) for r in rows])
        c.commit()
        print(f"universe {len(rows)}", flush=True)
    uni = [dict(zip(["symbol", "name", "industry", "tsymbol"],
                    r)) for r in c.execute("select symbol,name,industry,tsymbol from universe")]

    # 2) 日K（够回补到 2024-07）
    if not args.skip_kline:
        def job_k(r):
            try:
                return r["symbol"], C.fetch_kline(r["tsymbol"], KLINE_BARS)
            except Exception as e:  # noqa: BLE001
                return r["symbol"], f"ERR {type(e).__name__}: {e}"

        ok = bad = 0
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(job_k, r) for r in uni]
            for i, f in enumerate(as_completed(futs), 1):
                sym, bars = f.result()
                if isinstance(bars, str):
                    bad += 1
                    print("  [kline err]", sym, bars[:100], flush=True)
                else:
                    c.execute("delete from bars where symbol=?", (sym,))
                    c.executemany("insert or replace into bars values(?,?,?,?,?,?,?)",
                                  [(sym, b["date"], b["open"], b["close"], b["high"], b["low"], b["vol"]) for b in bars])
                    ok += 1
                if i % 50 == 0:
                    c.commit()
                    print(f"  kline {i}/{len(uni)} ok={ok} bad={bad}", flush=True)
        c.commit()
        # 指数
        try:
            idx = C.fetch_kline("sh000300", KLINE_BARS)
        except Exception:  # noqa: BLE001
            idx = C.fetch_index_sina(KLINE_BARS)
        c.execute("delete from bars where symbol='sh000300'")
        c.executemany("insert or replace into bars values(?,?,?,?,?,?,?)",
                      [("sh000300", b["date"], b["open"], b["close"], b["high"], b["low"], b["vol"]) for b in idx])
        c.commit()
        print(f"kline done ok={ok} bad={bad} index={len(idx)} first={idx[0]['date']} last={idx[-1]['date']} "
              f"({time.time()-t0:.0f}s)", flush=True)

    # 3) 公告全历史
    if not args.skip_ann:
        have = {r[0] for r in c.execute("select distinct symbol from anns")}
        targets = [r for r in uni if r["symbol"] not in have] if args.only_missing else uni
        print(f"ann targets={len(targets)} workers={args.ann_workers}", flush=True)

        def job_a(r):
            try:
                return r["symbol"], fetch_ann_pages(r["symbol"])
            except Exception as e:  # noqa: BLE001
                return r["symbol"], f"ERR {type(e).__name__}: {e}"

        ok = bad = tot = 0
        with ThreadPoolExecutor(max_workers=args.ann_workers) as ex:
            futs = [ex.submit(job_a, r) for r in targets]
            for i, f in enumerate(as_completed(futs), 1):
                sym, rows = f.result()
                if isinstance(rows, str):
                    bad += 1
                    print("  [ann err]", sym, rows[:100], flush=True)
                else:
                    c.execute("delete from anns where symbol=?", (sym,))
                    c.executemany("insert or replace into anns values(?,?,?,?,?)", rows)
                    ok += 1
                    tot += len(rows)
                if i % 50 == 0:
                    c.commit()
                    print(f"  ann {i}/{len(uni)} ok={ok} bad={bad} rows={tot}", flush=True)
        c.commit()
        print(f"ann done ok={ok} bad={bad} rows={tot} ({time.time()-t0:.0f}s)", flush=True)

    c.execute("insert or replace into meta values('fetched_at', ?)", (time.strftime("%Y-%m-%d %H:%M:%S"),))
    c.commit()
    for t in ["universe", "bars", "anns"]:
        print(t, c.execute(f"select count(*) from {t}").fetchone()[0])
    print("bars range", c.execute("select min(date), max(date) from bars where symbol!='sh000300'").fetchone())
    print("anns range", c.execute("select min(published), max(published) from anns").fetchone())


if __name__ == "__main__":
    main()
