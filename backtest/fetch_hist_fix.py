"""补抓 2014-06-01 起的历史公告（多线程、抗 567 限流、可中断续跑）。

只在「历史未补全」的股票上工作：判定 = 库内最早公告日期 晚于 max(2014-06-10, 该股首根K线)。
用法：python backtest/fetch_hist_fix.py [--sleep 1.2] [--workers 3] [--max-rounds 6]
"""
import argparse
import json
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from wb import collect as C  # noqa: E402

DB = ROOT / "data" / "bt.sqlite"
SINCE = "2014-06-01"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
LOCK = threading.Lock()


def _get(url, retries=8, base_wait=20.0, timeout=20):
    last = None
    for k in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://data.eastmoney.com/",
                                                       "Accept": "*/*"})
            return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore"))
        except urllib.error.HTTPError as e:
            last = e
            wait = base_wait if e.code in (567, 429, 403, 503) else 3.0
            time.sleep(wait * (1 + 0.3 * k))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(base_wait / 2)
    raise last


def fetch_ann_history(sym, sleep=1.2, max_pages=120):
    out = []
    for p in range(1, max_pages + 1):
        url = C.ANN_API + "?" + urllib.parse.urlencode({
            "sr": -1, "page_size": 100, "page_index": p, "ann_type": "A",
            "client_source": "web", "stock_list": sym,
        })
        d = _get(url)
        time.sleep(sleep)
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
            if not oldest or date < oldest:
                oldest = date
            m = re.search(r"(\d{2}:\d{2}:\d{2})", str(a.get("display_time") or ""))
            published = f"{date} {m.group(1) if m else '08:00:00'}"
            out.append((sym, art, published, title,
                        f"https://data.eastmoney.com/notices/detail/{sym}/{art}.html"))
        if oldest and oldest < SINCE:
            break
        if len(rows) < 100:
            break
    return out


def pending_symbols(c):
    q = """select u.symbol, (select min(published) from anns a where a.symbol=u.symbol),
                  (select min(date) from bars b where b.symbol=u.symbol)
           from universe u order by u.symbol"""
    out = []
    for sym, mnp, first_bar in c.execute(q):
        if not first_bar:
            continue
        thr = max("2014-06-10", first_bar)
        if mnp is None or mnp[:10] > thr:
            out.append(sym)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sleep", type=float, default=1.2)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--max-rounds", type=int, default=6)
    args = ap.parse_args()
    c = sqlite3.connect(DB, timeout=90)
    t0 = time.time()
    for rnd in range(1, args.max_rounds + 1):
        pend = pending_symbols(c)
        print(f"round {rnd}: pending {len(pend)} ({time.time()-t0:.0f}s)", flush=True)
        if not pend:
            break
        ok = bad = tot = 0

        def job(sym):
            try:
                return sym, fetch_ann_history(sym, sleep=args.sleep)
            except Exception as e:  # noqa: BLE001
                return sym, f"ERR {type(e).__name__}: {str(e)[:60]}"

        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(job, s) for s in pend]
            for i, f in enumerate(as_completed(futs), 1):
                sym, rows = f.result()
                if isinstance(rows, str):
                    bad += 1
                    print(f"  [{i}/{len(pend)}] {sym} FAIL {rows} ({time.time()-t0:.0f}s)", flush=True)
                    continue
                with LOCK:
                    c.execute("delete from anns where symbol=?", (sym,))
                    c.executemany("insert or replace into anns values(?,?,?,?,?)", rows)
                    c.commit()
                ok += 1
                tot += len(rows)
                if i % 10 == 0 or i == len(pend):
                    print(f"  [{i}/{len(pend)}] {sym} rows={len(rows)} ok={ok} bad={bad} tot={tot} ({time.time()-t0:.0f}s)", flush=True)
        if bad == 0:
            break
        time.sleep(20)
    print("anns", c.execute("select count(*), min(published), max(published) from anns").fetchone(), flush=True)


if __name__ == "__main__":
    main()
