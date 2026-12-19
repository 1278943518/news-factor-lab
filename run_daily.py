"""新闻因子工作台 · 每日主流程

用法：
  python -X utf8 run_daily.py               # 抓数 → 抽事件 → 打分 → 结算 → 生成看板 → 飞书推送
  python -X utf8 run_daily.py --no-push     # 不推送
  python -X utf8 run_daily.py --dry-push    # 打印推送文本但不发送
  python -X utf8 run_daily.py --limit 30    # 只抓前 30 只（调试用，不写生产库可用 --no-save）
"""
import argparse
import json
import sys
import time
import traceback
from datetime import datetime, timedelta

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from wb import config as C  # noqa: E402
from wb import collect, dashboard, extract, ledger, llm, push, score  # noqa: E402


def log(msg):
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--dry-push", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-save", action="store_true", help="调试：不写数据库/看板")
    ap.add_argument("--force", action="store_true", help="非交易日也强制生成与推送")
    ap.add_argument("--no-llm", action="store_true", help="关闭 DeepSeek 语义打分，只用词典规则")
    args = ap.parse_args()

    t0 = time.time()
    C.DATA.mkdir(parents=True, exist_ok=True)
    C.OUT.mkdir(parents=True, exist_ok=True)
    C.LOGS.mkdir(parents=True, exist_ok=True)
    log_path = C.LOGS / f"run_{datetime.now().strftime('%Y-%m-%d')}.log"
    lines = []

    def both(msg):
        log(msg)
        lines.append(msg)

    try:
        conn = ledger.connect()
        both("① 拉取股票池快照")
        snapshot = collect.fetch_universe()
        if args.limit:
            snapshot = snapshot[:args.limit]
        both(f"   成分 {len(snapshot)} 只（{C.UNIVERSE_NAME}）")
        if len(snapshot) < 20:
            raise RuntimeError("股票池异常过小")

        both("② 拉取基准指数日K")
        index_bars = collect.fetch_index()
        trade_dates = [b["date"] for b in index_bars]
        date = trade_dates[-1]
        td_index = {d: i for i, d in enumerate(trade_dates)}
        latest_idx = len(trade_dates) - 1
        both(f"   最新交易日 {date}，指数 {index_bars[-1]['close']:.2f}（{len(index_bars)} 根K线）")
        today = datetime.now().strftime("%Y-%m-%d")
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        # 允许两种触发：①交易日盘后（最新交易日=今天）；②次日凌晨刷新（最新交易日=昨天，补晚间公告/资讯）
        fresh = (date == today)
        overnight = (date == yesterday)
        if not args.no_save and not args.force and not (fresh or overnight):
            both(f"   今日 {today} 非交易日或行情尚未更新（最新交易日 {date}），跳过生成与推送；如需强制运行加 --force")
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return 0
        if overnight and not fresh:
            both("   次日凌晨刷新：重算前一交易日推荐与看板（同一天不重复记账）")

        both("③ 并发抓取个股 K线 / 资讯 / 公告")
        results, failed = collect.fetch_all(snapshot, log=lambda m: both(m))
        ok_count = sum(1 for r in results.values() if len(r.get("ok", {})) == 3)

        klines = {sym: (out.get("kline") or []) for sym, out in results.items()}
        # 单只抓取失败时退回库里上一次的K线，避免整只掉出评分
        stale = [sym for sym, bars in klines.items() if not bars]
        if stale and not args.no_save:
            for sym in stale:
                klines[sym] = ledger.load_klines(conn, sym, C.KLINE_BARS)
            both(f"   K线兜底：{len(stale)} 只使用库内历史K线 {stale[:5]}")
        new_articles = 0
        new_events = 0
        llm_events = 0
        llm_diag = ""
        new_items_all = None
        since_event = (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=120)).strftime("%Y-%m-%d")
        seen = {}
        name_map = {r["symbol"]: r["name"] for r in snapshot}
        existing_ev = 0

        if not args.no_save:
            for sym, res in results.items():
                bars = res.get("kline") or []
                if bars:
                    ledger.save_klines(conn, sym, bars)
            # 未重复入库的旧文章不重复计 new
            for sym, res in results.items():
                for kind in ("news", "ann"):
                    for a in res.get(kind) or []:
                        cur = conn.execute("SELECT 1 FROM articles WHERE article_code=? AND symbol=?",
                                           (a["article_code"], sym)).fetchone()
                        seen[a["article_code"], sym] = ledger.now_iso() if cur is None else ""
            # 本次新入库的资讯/公告 → 批量收集用于语义打分（只判新条目，不重跑历史）
            new_items_all = []
            for sym, res in results.items():
                for kind in ("news", "ann"):
                    for a in res.get(kind) or []:
                        if seen.get((a["article_code"], sym)):
                            new_items_all.append({
                                "symbol": sym, "name": name_map.get(sym, ""), "title": a["title"],
                                "kind": kind, "article_code": a["article_code"], "published": a["published"],
                                "url": a.get("url", ""), "source": a.get("source", "news")})
            llm_by_article = {}
            if not args.no_llm:
                both(f"   DeepSeek 语义打分：新条目 {len(new_items_all)} 条")
                l_events, l_stats = llm.classify_items(new_items_all, workers=4)
                llm_events = len(l_events)
                if l_stats.get("err") and not l_stats.get("calls"):
                    llm_diag = f"语义打分不可用（{l_stats['err'][:60]}），本次全量回退词典规则"
                else:
                    llm_diag = (f"语义打分调用 {l_stats['calls']} 次、命中 {l_stats['llm_hit']}/{l_stats['items']} 条"
                                + (f"、失败批次 {l_stats['failed']}（{l_stats['err'][:50]}）" if l_stats["failed"] else ""))
                both("   " + llm_diag)
                for e in l_events:
                    llm_by_article.setdefault((e["symbol"], e["article_code"]), []).append(e)
            for sym, res in results.items():
                for kind in ("news", "ann"):
                    items = [a for a in (res.get(kind) or []) if seen.get((a["article_code"], sym))]
                    new_articles += ledger.save_articles(conn, items, seen)
                    for a in items:
                        evs = llm_by_article.get((sym, a["article_code"]))
                        if not evs:
                            evs = extract.classify_article(a, name_map.get(sym, ""))
                        if evs:
                            new_events += ledger.save_events(conn, evs)
                            existing_ev += len(evs)
            conn.commit()
        else:
            for sym, res in results.items():
                for kind in ("news", "ann"):
                    for a in res.get(kind) or []:
                        new_articles += 1
                        new_events += len(extract.classify_article(a, name_map.get(sym, "")))

        # 读取回看窗口内的全部事件（库内累计 + 本次新增）
        if args.no_save:
            events_raw = []
            for sym, res in results.items():
                for kind in ("news", "ann"):
                    for a in res.get(kind) or []:
                        for e in extract.classify_article(a, name_map.get(sym, "")):
                            events_raw.append({**e, "published": a["published"]})
        else:
            since_keep = (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=130)).strftime("%Y-%m-%d")
            events_raw = ledger.load_events(conn, since_keep)
        events_by_symbol = {}
        for e in events_raw:
            events_by_symbol.setdefault(e["symbol"], []).append(e)
        both(f"   抓取完成：三源全成 {ok_count}/{len(snapshot)}，失败 {failed}；新增资讯/公告 {new_articles} 条，新增事件 {new_events} 条"
             + (f"（其中语义打分命中 {llm_events} 条）" if llm_events else ""))

        both("④ 因子打分与选股")
        _, rows = score.score_all(snapshot, klines, events_by_symbol, index_bars)
        score.attach_evidence(rows, events_by_symbol, td_index, trade_dates, latest_idx)
        short, long_, overlap, picks = score.build_picks(rows)
        for p in picks:
            p["date"] = date
        if not args.no_save:
            ledger.save_scores(conn, date, rows)
            ledger.save_picks(conn, date, picks)
            conn.commit()

        both("⑤ 结算历史推荐")
        closed_now = 0
        if not args.no_save:
            closed_now = ledger.evaluate_picks(conn, trade_dates, index_bars)
            conn.commit()
        closed = ledger.pick_stats(conn) if not args.no_save else []
        stats_short = ledger.stats_summary([r for r in closed if r["horizon"] == "short"])
        stats_long = ledger.stats_summary([r for r in closed if r["horizon"] == "long"])

        runs = [] if args.no_save else ledger.run_days(conn)
        if date not in runs and not args.no_save:
            runs.append(date)
        ov = score.market_overview(snapshot, index_bars, rows, trade_dates)

        meta = {
            "date": date, "articles_new": new_articles, "events_new": new_events,
            "diag": (f"本次运行 {datetime.now().strftime('%Y-%m-%d %H:%M')} · 三源全成 {ok_count}/{len(snapshot)} · "
                     f"失败 {failed} · 新增资讯/公告 {new_articles} 条 · 新增事件 {new_events} 条 · "
                     f"语义打分：{llm_diag or ('已关闭' if args.no_llm else '无新条目')} · "
                     f"本次结算 {closed_now} 笔 · 评分口径 v2 · 数据源：东财行情/资讯/公告 + 腾讯日K（前复权）"),
        }

        if not args.no_save:
            html_doc = dashboard.build(date, meta, ov, short, long_, overlap, rows,
                                        ledger.pick_stats(conn, limit=24), stats_short, stats_long, runs)
            out_html = C.OUT / "dashboard.html"
            dashboard.write(out_html, html_doc)
            snap = {
                "date": date, "generated_at": ledger.now_iso(), "overview": ov,
                "short": [{"symbol": r["symbol"], "name": r["name"], "score": round(r["short_score"], 4),
                           "rank_short": r["rank_short"]} for r in short],
                "long": [{"symbol": r["symbol"], "name": r["name"], "score": round(r["long_score"], 4),
                          "rank_long": r["rank_long"]} for r in long_],
                "overlap": [r["symbol"] for r in overlap],
                "stats_short": stats_short, "stats_long": stats_long,
                "articles_new": new_articles, "events_new": new_events,
            }
            (C.OUT / f"daily_{date}.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
            (C.OUT / f"daily_{date}.txt").write_text(
                push.build_text(date, ov, short, long_, overlap, stats_short, stats_long, runs), encoding="utf-8")
            ledger.record_run(conn, {"date": date, "universe": len(snapshot), "scored": len(rows),
                                     "ok_count": ok_count, "articles_new": new_articles,
                                     "events_new": new_events, "status": "ok"} if ok_count >= len(snapshot) * 0.8
                              else {"date": date, "universe": len(snapshot), "scored": len(rows),
                                    "ok_count": ok_count, "articles_new": new_articles,
                                    "events_new": new_events, "status": "degraded",
                                    "note": f"失败 {failed}"})
        both(f"   可评分 {len(rows)}/{len(snapshot)}；事件驱动 Top3: " + "、".join(r["name"] for r in short[:3])
             + "；趋势+事件 Top3: " + "、".join(r["name"] for r in long_[:3]))

        both("⑥ 生成看板与推送")
        if not args.no_save:
            both(f"   看板 {out_html}")
        if not args.no_push:
            text = push.build_text(date, ov, short, long_, overlap, stats_short, stats_long, runs)
            if args.dry_push or args.no_save:
                both("   [dry] 推送文本:\n" + text)
            else:
                res = push.send_text(text)
                both(f"   飞书推送: {res}")
                if not res.get("ok"):
                    both("   [warn] 飞书返回非成功: " + json.dumps(res, ensure_ascii=False)[:200])
        both(f"完成，用时 {time.time()-t0:.1f}s")
        status = 0
    except Exception as e:  # noqa: BLE001
        both("失败: " + repr(e))
        both(traceback.format_exc())
        status = 1
        try:
            if not args.no_save:
                ledger.record_run(conn, {"date": datetime.now().strftime("%Y-%m-%d"), "universe": 0,
                                         "scored": 0, "ok_count": 0, "articles_new": 0, "events_new": 0,
                                         "status": "failed", "note": repr(e)[:200]})
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    return status


if __name__ == "__main__":
    sys.exit(main())
