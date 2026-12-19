"""横截面打分：新闻因子（短/长窗口衰减）+ 量价因子，稳健标准化后合成。"""
import math
import statistics
from bisect import bisect_right

from . import config as C


def _clip(x, lo=-3.0, hi=3.0):
    return max(lo, min(hi, x))


def robust_z(values):
    """按中位数 / MAD 做稳健标准化，截尾 ±3；MAD 为 0 时退回标准差。"""
    vals = [v for v in values if v is not None and not (isinstance(v, float) and math.isnan(v))]
    if len(vals) < 3:
        return lambda v: 0.0 if v is None else _clip(v)
    med = statistics.median(vals)
    mad = statistics.median([abs(v - med) for v in vals])
    scale = 1.4826 * mad
    if scale <= 1e-12:
        scale = statistics.pstdev(vals)
    if scale <= 1e-12:
        return lambda v: 0.0 if v is None else _clip(v)
    return lambda v: 0.0 if v is None else _clip((v - med) / scale)


def effective_td(published, td_index, trade_dates):
    """事件生效交易日：15:00 前发布按当日，盘后按下一交易日。返回交易日序号或 None。"""
    d = published[:10]
    hm = published[11:16]
    try:
        hh, mm = int(hm[:2]), int(hm[3:5])
    except (ValueError, IndexError):
        hh, mm = 8, 0
    if (hh, mm) >= (15, 0):
        i = bisect_right(trade_dates, d)
        return i if i < len(trade_dates) else None
    return td_index.get(d)


def _daily_ret(bars):
    out = []
    for a, b in zip(bars, bars[1:]):
        if a["close"]:
            out.append(b["close"] / a["close"] - 1.0)
    return out


def price_factors(bars):
    closes = [b["close"] for b in bars]
    if len(closes) < C.MIN_BARS or not closes[-1]:
        return None
    n = len(closes)
    rets = _daily_ret(bars[-21:])
    vol20 = statistics.pstdev(rets) if len(rets) > 1 else 0.0
    ma60 = sum(closes[-60:]) / 60.0
    return {
        "mom5": closes[-1] / closes[-6] - 1.0,
        "mom20": closes[-1] / closes[-21] - 1.0,
        "mom60": closes[-1] / closes[-61] - 1.0,
        "trend60": closes[-1] / ma60 - 1.0,
        "vol20": vol20,
    }


def _merge_events(events, td_index, trade_dates, latest_idx):
    """同一(td,type)先合并：取最大权重 + 重复加成(上限+0.45)。"""
    merged = {}
    for e in events:
        eff = effective_td(e["published"], td_index, trade_dates)
        if eff is None or eff > latest_idx:
            continue
        age = latest_idx - eff
        if age > C.EVENT_LOOKBACK:
            continue
        key = (eff, e["type"])
        cur = merged.get(key)
        if cur is None:
            merged[key] = {"w": e["weight"], "n": 1, "age": age}
        else:
            cur["n"] += 1
            cur["w"] = e["weight"] if e["polarity"] > 0 else min(cur["w"], e["weight"])
    return merged


def news_scores(events, td_index, trade_dates, latest_idx):
    """事件 → 短/中/长窗口衰减分。

    口径（2026-12-18 候选口径回测确认）：
    - 短窗口 5/20 日（进 S_short）只用公告事件（source=ann）；
    - 长窗口 60 日（进 S_long）用公告 + 清洗后的资讯事件。
    资讯事件进短窗口会拖累事件驱动分（年化 -1.4pp、回撤 +2.6pp），进长窗口则提升趋势+事件分（+6.0pp）。
    """
    ann_only = [e for e in events if e.get("source") == "ann"]
    all_m = _merge_events(events, td_index, trade_dates, latest_idx)
    ann_m = _merge_events(ann_only, td_index, trade_dates, latest_idx)

    def _add(merged, age_cap, decay):
        tot = 0.0
        for m in merged.values():
            age = m["age"]
            if age_cap is not None and age > age_cap:
                continue
            bonus = min(0.45, 0.15 * (m["n"] - 1))
            w = m["w"] + bonus if m["w"] >= 0 else m["w"] - bonus
            tot += w * (decay ** age)
        return tot

    s5 = _add(ann_m, 4, C.DECAY5)
    s20 = _add(ann_m, 19, C.DECAY20)
    s60 = _add(all_m, None, C.DECAY60)
    return s5, s20, s60


def score_all(snapshot, klines, events_by_symbol, index_bars):
    """返回 (trade_dates, scored_rows)。scored_rows 已按短线分排名。"""
    trade_dates = [b["date"] for b in index_bars]
    td_index = {d: i for i, d in enumerate(trade_dates)}
    latest_idx = len(trade_dates) - 1

    raw = []
    for s in snapshot:
        sym = s["symbol"]
        name = s["name"]
        if "ST" in name.upper() or "退" in name:
            continue
        if not s.get("price") or s["price"] <= 0:
            continue
        if (s.get("amount") or 0) < C.MIN_AMOUNT:
            continue
        bars = klines.get(sym) or []
        pf = price_factors(bars)
        if pf is None:
            continue
        s5, s20, s60 = news_scores(events_by_symbol.get(sym, []), td_index, trade_dates, latest_idx)
        raw.append({
            "symbol": sym, "name": name, "industry": s["industry"],
            "price": s["price"], "pct": s["pct"], "amount": s.get("amount"),
            "turnover": s.get("turnover"), "pe": s.get("pe"), "pb": s.get("pb"),
            "mktcap": s.get("mktcap"), "mainflow": s.get("mainflow"),
            "news5": s5, "news20": s20, "news60": s60, **pf,
        })
    if len(raw) < 10:
        raise RuntimeError(f"可评分股票过少: {len(raw)}")

    zs = {k: robust_z([r[k] for r in raw]) for k in
          ["news5", "news20", "news60", "mom5", "mom20", "mom60", "trend60", "vol20"]}
    for r in raw:
        r["short_score"] = sum(w * zs[k](r[k]) for k, w in C.W_SHORT.items())
        r["long_score"] = sum(w * zs[k](r[k]) for k, w in C.W_LONG.items())
        r["z"] = {k: round(zs[k](r[k]), 3) for k in zs}

    raw.sort(key=lambda r: r["short_score"], reverse=True)
    for i, r in enumerate(raw, 1):
        r["rank_short"] = i
    raw.sort(key=lambda r: r["long_score"], reverse=True)
    for i, r in enumerate(raw, 1):
        r["rank_long"] = i
    return trade_dates, raw


def attach_evidence(rows, events_by_symbol, td_index, trade_dates, latest_idx):
    """给每行挂上最近的证据事件（正/负各最多 3 条），并附带原始新闻计数。"""
    for r in rows:
        evs = []
        short_evs = []
        for e in events_by_symbol.get(r["symbol"], []):
            eff = effective_td(e["published"], td_index, trade_dates)
            if eff is None or eff > latest_idx:
                continue
            age = latest_idx - eff
            if age > C.EVENT_LOOKBACK:
                continue
            item = {
                "type": e["type"], "label": e["label"], "polarity": e["polarity"],
                "weight": e["weight"], "date": e["date"][5:], "published": e["published"][:16],
                "title": e["title"], "url": e["url"], "source": e["source"], "age": age,
            }
            evs.append(item)
            if age <= 4:
                short_evs.append(item)
        # 短线证据：5 日内按 |weight| 排序；中长线证据：60 日内按 |weight|*衰减 排序
        short_evs.sort(key=lambda x: (abs(x["weight"]), -x["age"]), reverse=True)
        evs.sort(key=lambda x: (abs(x["weight"]) * (C.DECAY60 ** x["age"])), reverse=True)
        r["evidence_short"] = short_evs[:4]
        r["evidence_long"] = evs[:4]
        r["ev_short_n"] = len(short_evs)
        r["ev_long_n"] = len(evs)


def build_picks(rows):
    short = sorted(rows, key=lambda r: r["short_score"], reverse=True)[:C.TOP_N_SHORT]
    long_ = sorted(rows, key=lambda r: r["long_score"], reverse=True)[:C.TOP_N_LONG]
    overlap = sorted([r for r in rows if r["rank_short"] <= C.OVERLAP_RANK and r["rank_long"] <= C.OVERLAP_RANK],
                     key=lambda r: r["short_score"] + r["long_score"], reverse=True)
    picks = []
    for i, r in enumerate(short, 1):
        picks.append({"date": None, "horizon": "short", "rank": i, "symbol": r["symbol"],
                      "name": r["name"], "score": round(r["short_score"], 4)})
    for i, r in enumerate(long_, 1):
        picks.append({"date": None, "horizon": "long", "rank": i, "symbol": r["symbol"],
                      "name": r["name"], "score": round(r["long_score"], 4)})
    return short, long_, overlap, picks


def market_overview(snapshot, index_bars, rows, trade_dates):
    last = index_bars[-1]
    prev = index_bars[-2] if len(index_bars) > 1 else last
    pct = (last["close"] / prev["close"] - 1.0) * 100 if prev["close"] else 0.0
    def chg(n):
        if len(index_bars) <= n:
            return None
        return (last["close"] / index_bars[-1 - n]["close"] - 1.0) * 100
    up = sum(1 for s in snapshot if (s.get("pct") or 0) > 0)
    down = sum(1 for s in snapshot if (s.get("pct") or 0) < 0)
    flat = len(snapshot) - up - down
    ind = {}
    for s in snapshot:
        if s.get("pct") is None or s.get("industry") in (None, "", "—", "未分类"):
            continue
        ind.setdefault(s["industry"], []).append(s["pct"])
    inds = [{"industry": k, "n": len(v), "avg": sum(v) / len(v)} for k, v in ind.items() if len(v) >= 4]
    inds.sort(key=lambda x: x["avg"], reverse=True)
    return {
        "date": last["date"], "close": last["close"], "pct": pct,
        "chg5": chg(5), "chg20": chg(20),
        "up": up, "down": down, "flat": flat,
        "ind_top": inds[:6], "ind_bottom": inds[-6:][::-1],
        "scored": len(rows), "total": len(snapshot),
    }
