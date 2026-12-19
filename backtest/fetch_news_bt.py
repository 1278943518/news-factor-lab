"""回补 2025-01-01 至今的个股历史资讯（腾讯自选股个股资讯接口，type=2，n=50，可深翻页）。

写入 data/bt.sqlite 表 news(symbol, nid, published, title, src, url, newstype)。
幂等：按 nid 主键 INSERT OR IGNORE；某只股票已有 >=2025-01-01 的完整覆盖时可 --only-missing 跳过？
（这里不做精确判断：--only-missing 仅跳过已有任意记录的股票，重跑用 --symbols 指定。）
"""
import argparse
import json
import sqlite3
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "bt.sqlite"
SINCE = "2025-01-01 00:00:00"
API = "https://proxy.finance.qq.com/ifzqgtimg/appstock/news/info/search"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
      "Referer": "https://gu.qq.com/"}


def http_json(url, timeout=15):
    req = urllib.request.Request(url, headers=UA)
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore"))


def fetch_symbol(tsym, since=SINCE, max_pages=420, n=50, sleep=0.05, start_page=1):
    """翻页直到最旧一条早于 since 或空页。返回 (rows, pages, err)。"""
    out = []
    pages = 0
    for pg in range(start_page, start_page + max_pages):
        url = f"{API}?symbol={tsym}&page={pg}&n={n}&type=2"
        d = None
        for attempt in range(3):
            try:
                d = http_json(url)
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    return out, pages, f"page {pg}: {type(e).__name__} {str(e)[:60]}"
                time.sleep(1.0 + attempt)
        data = d.get("data") if isinstance(d, dict) else None
        rows = (data or {}).get("data") or []
        pages += 1
        if not rows:
            break
        oldest = min(str(r.get("time") or "") for r in rows)
        for r in rows:
            out.append((r.get("id"), r.get("time"), (r.get("title") or "").strip(), r.get("src") or "",
                        r.get("url") or "", str(r.get("newstype") or ""), str(r.get("typeStr") or "")))
        if oldest and oldest < since:
            break
        if sleep:
            time.sleep(sleep)
    return out, pages, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=SINCE)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--max-pages", type=int, default=420)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only-missing", action="store_true")
    ap.add_argument("--symbols", default="", help="逗号分隔代码，只跑这些")
    ap.add_argument("--start-page", type=int, default=1)
    args = ap.parse_args()

    c = sqlite3.connect(DB, timeout=60)
    c.execute("""create table if not exists news(
        nid text primary key, symbol text, published text, title text, src text, url text,
        newstype text, typestr text)""")
    c.execute("create index if not exists idx_news_sym_pub on news(symbol, published)")
    c.commit()
    uni = c.execute("select symbol, tsymbol from universe order by symbol").fetchall()
    if args.only_missing:
        have = {r[0] for r in c.execute("select distinct symbol from news")}
        uni = [u for u in uni if u[0] not in have]
    if args.symbols:
        want = set(args.symbols.split(","))
        uni = [u for u in uni if u[0] in want]
    if args.limit:
        uni = uni[:args.limit]
    print(f"开始：{len(uni)} 只，since={args.since}，workers={args.workers}", flush=True)

    t0 = time.time()
    ok = bad = total_new = 0
    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_symbol, u[1], args.since, args.max_pages, 50, 0.05, args.start_page): u for u in uni}
        for fut in as_completed(futs):
            sym, tsym = futs[fut]
            try:
                rows, pages, err = fut.result()
            except Exception as e:  # noqa: BLE001
                rows, pages, err = [], 0, f"{type(e).__name__} {e}"
            before = c.total_changes
            c.executemany(
                "insert or ignore into news(nid,symbol,published,title,src,url,newstype,typestr) values (?,?,?,?,?,?,?,?)",
                [(r[0], sym, r[1], r[2], r[3], r[4], r[5], r[6]) for r in rows if r[0] and r[1]])
            c.commit()
            total_new += c.total_changes - before
            done += 1
            if err:
                bad += 1
                print(f"  [{done}/{len(uni)}] {sym} 失败 {err} (已取 {len(rows)} 条/{pages}页)", flush=True)
            else:
                ok += 1
                if done % 10 == 0 or pages > 150:
                    old = min((r[1] for r in rows), default="")
                    print(f"  [{done}/{len(uni)}] {sym} {len(rows)} 条 / {pages} 页, 最早 {old[:10]}, 用时 {time.time()-t0:.0f}s", flush=True)
    print(f"完成：ok={ok} bad={bad} 新增 {total_new} 条，总用时 {time.time()-t0:.0f}s", flush=True)
    for r in c.execute("select count(*), count(distinct symbol), min(published), max(published) from news"):
        print("news 概况:", r, flush=True)
    c.close()


if __name__ == "__main__":
    main()
