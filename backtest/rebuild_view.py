"""离线重建看板（不联网）：从 wb.sqlite 的最新 scores/picks/runs 重建 output/dashboard.html。"""
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wb import config as C  # noqa: E402
from wb import dashboard, ledger, push, score  # noqa: E402


def main():
    conn = ledger.connect()
    date = conn.execute("select max(date) from scores").fetchone()[0]
    rows = [json.loads(p) for (p,) in conn.execute("select payload from scores where date=?", (date,))]
    bt = sqlite3.connect(str(C.DATA / "bt.sqlite"))
    index_bars = [dict(zip(["date", "open", "close", "high", "low", "vol"], r)) for r in
                  bt.execute("select date,open,close,high,low,vol from bars where symbol=? order by date", (C.INDEX_SYMBOL,))][-C.KLINE_BARS:]
    bt.close()
    trade_dates = [b["date"] for b in index_bars]
    short, long_, overlap, _ = score.build_picks(rows)
    closed = ledger.pick_stats(conn, limit=24)
    stats_short = ledger.stats_summary(ledger.pick_stats(conn, horizon="short"))
    stats_long = ledger.stats_summary(ledger.pick_stats(conn, horizon="long"))
    runs = ledger.run_days(conn)
    ov = score.market_overview(rows, index_bars, rows, trade_dates)
    r = conn.execute("select articles_new, events_new, ok_count, universe, scored from runs where date=? order by finished_at desc limit 1", (date,)).fetchone()
    an, en = (r[0], r[1]) if r else (0, 0)
    meta = {
        "date": date, "articles_new": an, "events_new": en,
        "diag": (f"看板重建 {datetime.now().strftime('%Y-%m-%d %H:%M')}（离线，取自库内 {date} 评分）· 持有期：事件驱动 {C.SHORT_HOLD} 日 / 趋势+事件 {C.LONG_HOLD} 日"),
    }
    html = dashboard.build(date, meta, ov, short, long_, overlap, rows, closed, stats_short, stats_long, runs)
    out = C.OUT / "dashboard.html"
    dashboard.write(out, html)
    (C.OUT / f"daily_{date}.txt").write_text(
        push.build_text(date, ov, short, long_, overlap, stats_short, stats_long, runs), encoding="utf-8")
    print("rebuilt", out, len(html), "chars; rows", len(rows))


if __name__ == "__main__":
    main()
