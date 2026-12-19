import json
import sqlite3
from datetime import datetime, timedelta, timezone

from . import config as C

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles(
  article_code TEXT, symbol TEXT, published TEXT, title TEXT, content TEXT,
  url TEXT, media TEXT, source TEXT, first_seen TEXT, PRIMARY KEY(article_code, symbol));
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  symbol TEXT, date TEXT, published TEXT, type TEXT, polarity INTEGER, weight REAL,
  label TEXT, title TEXT, url TEXT, source TEXT, article_code TEXT, first_seen TEXT,
  UNIQUE(symbol, article_code, type));
CREATE TABLE IF NOT EXISTS klines(
  symbol TEXT, date TEXT, open REAL, close REAL, high REAL, low REAL, vol REAL,
  PRIMARY KEY(symbol, date));
CREATE TABLE IF NOT EXISTS scores(
  date TEXT, symbol TEXT, name TEXT, industry TEXT, price REAL, pct REAL,
  short_score REAL, long_score REAL, rank_short INTEGER, rank_long INTEGER,
  payload TEXT, PRIMARY KEY(date, symbol));
CREATE TABLE IF NOT EXISTS picks(
  date TEXT, horizon TEXT, rank INTEGER, symbol TEXT, name TEXT, score REAL,
  entry_date TEXT, entry_price REAL, exit_date TEXT, exit_price REAL,
  hold_days INTEGER, ret REAL, bench_ret REAL, excess REAL, status TEXT,
  PRIMARY KEY(date, horizon, symbol));
CREATE TABLE IF NOT EXISTS runs(
  date TEXT PRIMARY KEY, finished_at TEXT, universe INTEGER, scored INTEGER,
  ok_count INTEGER, articles_new INTEGER, events_new INTEGER, status TEXT, note TEXT);
"""


def now_iso():
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def connect():
    C.DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(C.DB))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    try:  # 迁移：老库补 engine 列（rule / llm）
        conn.execute("ALTER TABLE events ADD COLUMN engine TEXT DEFAULT 'rule'")
    except Exception:  # noqa: BLE001
        pass
    return conn


def save_klines(conn, symbol, bars):
    conn.executemany(
        "INSERT OR REPLACE INTO klines(symbol,date,open,close,high,low,vol) VALUES(?,?,?,?,?,?,?)",
        [(symbol, b["date"], b["open"], b["close"], b["high"], b["low"], b["vol"]) for b in bars])


def load_klines(conn, symbol, limit):
    rows = conn.execute("SELECT date,open,close,high,low,vol FROM klines WHERE symbol=? ORDER BY date DESC LIMIT ?",
                        (symbol, limit)).fetchall()
    return [dict(r) for r in rows][::-1]


def save_articles(conn, items, seen):
    n = 0
    for a in items:
        cur = conn.execute(
            "INSERT OR IGNORE INTO articles(article_code,symbol,published,title,content,url,media,source,first_seen)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (a["article_code"], a["symbol"], a["published"], a["title"], a["content"],
             a["url"], a.get("media", ""), a.get("source", "news"),
             seen.get((a["article_code"], a["symbol"])) or now_iso()))
        n += cur.rowcount
    return n


def load_articles(conn, since_date):
    rows = conn.execute("SELECT * FROM articles WHERE substr(published,1,10)>=?", (since_date,)).fetchall()
    return [dict(r) for r in rows]


def save_events(conn, events):
    n = 0
    for e in events:
        cur = conn.execute(
            "INSERT OR IGNORE INTO events(symbol,date,published,type,polarity,weight,label,title,url,source,article_code,first_seen,engine)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (e["symbol"], e["date"], e["published"], e["type"], e["polarity"], e["weight"],
             e["label"], e["title"], e["url"], e["source"], e["article_code"], now_iso(), e.get("engine", "rule")))
        n += cur.rowcount
    return n


def load_events(conn, since_date):
    rows = conn.execute("SELECT * FROM events WHERE date>=? ORDER BY published DESC", (since_date,)).fetchall()
    return [dict(r) for r in rows]


def save_scores(conn, date, rows):
    conn.execute("DELETE FROM scores WHERE date=?", (date,))
    conn.executemany(
        "INSERT INTO scores(date,symbol,name,industry,price,pct,short_score,long_score,rank_short,rank_long,payload)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        [(date, r["symbol"], r["name"], r["industry"], r["price"], r["pct"],
          r["short_score"], r["long_score"], r["rank_short"], r["rank_long"],
          json.dumps(r, ensure_ascii=False)) for r in rows])


def save_picks(conn, date, picks):
    # 同一交易日重跑时先清掉当天旧推荐，避免不同次运行的名单混在一起
    conn.execute("DELETE FROM picks WHERE date=?", (date,))
    for p in picks:
        conn.execute(
            "INSERT OR REPLACE INTO picks(date,horizon,rank,symbol,name,score,status) VALUES(?,?,?,?,?,?,?)",
            (date, p["horizon"], p["rank"], p["symbol"], p["name"], p["score"], "open"))


def next_trade_date(trade_dates, date):
    for d in trade_dates:
        if d > date:
            return d
    return None


def evaluate_picks(conn, trade_dates, index_bars):
    """对未结算的历史推荐按真实行情结算：次日开盘买入，持有 N 个交易日后收盘卖出。"""
    idx_map = {b["date"]: b for b in index_bars}
    td_idx = {d: i for i, d in enumerate(trade_dates)}
    picks = conn.execute("SELECT rowid,* FROM picks WHERE status='open'").fetchall()
    closed = 0
    for p in picks:
        hold = C.SHORT_HOLD if p["horizon"] == "short" else C.LONG_HOLD
        bars = conn.execute("SELECT date,open,close FROM klines WHERE symbol=? AND date>? ORDER BY date",
                            (p["symbol"], p["date"])).fetchall()
        if len(bars) < hold:
            continue
        entry, exit_ = bars[0], bars[hold - 1]
        ret = exit_["close"] / entry["open"] - 1.0
        # 基准同口径：信号日次日开盘 → 同日收盘
        ib = [idx_map[d] for d in trade_dates if d > p["date"]][:hold]
        if len(ib) < hold:
            continue
        bench = ib[-1]["close"] / ib[0]["open"] - 1.0
        conn.execute(
            "UPDATE picks SET entry_date=?,entry_price=?,exit_date=?,exit_price=?,hold_days=?,ret=?,bench_ret=?,excess=?,status='closed'"
            " WHERE rowid=?",
            (entry["date"], entry["open"], exit_["date"], exit_["close"], hold, ret, bench, ret - bench, p["rowid"]))
        closed += 1
    return closed


def pick_stats(conn, horizon=None, since=None, limit=None):
    sql = "SELECT * FROM picks WHERE status='closed'"
    args = []
    if horizon:
        sql += " AND horizon=?"
        args.append(horizon)
    if since:
        sql += " AND date>=?"
        args.append(since)
    sql += " ORDER BY date DESC, rank ASC"
    rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
    if limit:
        rows = rows[:limit]
    return rows


def stats_summary(rows):
    n = len(rows)
    if not n:
        return {"n": 0, "win": None, "excess_win": None, "avg": None, "avg_excess": None}
    win = sum(1 for r in rows if r["ret"] > 0) / n
    exwin = sum(1 for r in rows if r["excess"] > 0) / n
    avg = sum(r["ret"] for r in rows) / n
    avgex = sum(r["excess"] for r in rows) / n
    return {"n": n, "win": win, "excess_win": exwin, "avg": avg, "avg_excess": avgex}


def record_run(conn, info):
    conn.execute(
        "INSERT OR REPLACE INTO runs(date,finished_at,universe,scored,ok_count,articles_new,events_new,status,note)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (info["date"], now_iso(), info["universe"], info["scored"], info["ok_count"],
         info["articles_new"], info["events_new"], info["status"], info.get("note", "")))
    conn.commit()


def run_days(conn):
    return [r["date"] for r in conn.execute("SELECT date FROM runs WHERE status='ok' ORDER BY date").fetchall()]
