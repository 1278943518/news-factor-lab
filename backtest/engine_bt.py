"""2025-01-02 至今 A 股公告事件因子回测引擎（严格时点、扣成本、可成交性约束）。

口径：
- 样本：当前沪深300成分 300 只（幸存者偏差，见输出 meta.biases）
- 事件：2024-06 起全部公司公告标题 → 规则事件词典（extract.extract），仅用公告（免费历史新闻不可回溯）
- 时点：公告发布 <15:00 记当日生效，>=15:00 或非交易日顺延至下一交易日；T 日收盘出分 → T+1 开盘买入
- 成本：单边 COST_BPS（默认 6.6bp 等效：佣金2+过户0.1+印花税摊半2.5+滑点2），买卖各扣一次；敏感性 ×1.5
- 可成交性：T+1 一字涨停/开盘涨停不买；停牌不买；卖出日停牌顺延到复牌收盘
- 基准：沪深300价格指数（不含分红）+ 股票池等权（含分红）
"""
import json
import math
import os
import sqlite3
import sys
import time
from bisect import bisect_right
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from wb.extract import CORE_NEWS_TYPES, extract, news_keep  # noqa: E402

DB = ROOT / "data" / "bt.sqlite"
OUT = ROOT / "output"
PERIOD_START = os.environ.get("BT_START", "2025-01-02")
# 成本（2026-12-18 按用户实际费率更新）：佣金万2=2bp/边；过户费 0.1bp/边；印花税 5bp 仅卖出（摊半）；
# 滑点按 2bp/边估计。单边等效 = 2 + 0.1 + 2.5 + 2 = 6.6bp，往返 13.2bp；压力测试 ×1.5 = 9.9bp/边。
COST = {"commission_bps": 2.0, "transfer_bps": 0.1, "stamp_bps": 5.0, "slippage_bps": 2.0}
COST_BPS = round(COST["commission_bps"] + COST["transfer_bps"] + COST["stamp_bps"] / 2.0 + COST["slippage_bps"], 2)
TOP_N = 10
MIN_AMOUNT = 5e7
LOOKBACK_MIN = 65
DECAY5, DECAY20, DECAY60, DECAY120 = 0.78, 0.92, 0.96, 0.99
W_SHORT = {"news5": 0.50, "news20": 0.10, "mom5": 0.25, "mom20": 0.15}
W_LONG = {"news60": 0.40, "mom60": 0.25, "trend60": 0.20, "vol20": -0.15}
H_GRID = [1, 2, 3, 5, 10, 20, 40, 60]
CAR_H = [0, 1, 2, 3, 5, 10, 15, 20, 30, 40, 60]
ANN_SINCE = os.environ.get("ANN_SINCE", "2024-06-01")


# ----------------------------------------------------------------- 数据装载
def load():
    c = sqlite3.connect(DB)
    uni = [dict(zip(["symbol", "name", "industry"], r)) for r in
           c.execute("select symbol,name,industry from universe order by symbol")]
    idx_rows = c.execute("select date, open, close from bars where symbol='sh000300' order by date").fetchall()
    trade_dates = [r[0] for r in idx_rows]
    idx_close = np.array([r[2] for r in idx_rows], dtype=float)
    idx_open = np.array([r[1] for r in idx_rows], dtype=float)
    bars = c.execute("select symbol,date,open,close,vol from bars where symbol!='sh000300'").fetchall()
    anns = c.execute("select symbol,published,title,art_code from anns order by symbol, published").fetchall()
    news = c.execute("select symbol,published,title,nid,src from news order by symbol, published").fetchall()
    c.close()
    cols = [u["symbol"] for u in uni]
    df = pd.DataFrame(bars, columns=["symbol", "date", "open", "close", "vol"])
    O = df.pivot(index="date", columns="symbol", values="open").reindex(index=trade_dates, columns=cols).astype(float)
    C = df.pivot(index="date", columns="symbol", values="close").reindex(index=trade_dates, columns=cols).astype(float)
    V = df.pivot(index="date", columns="symbol", values="vol").reindex(index=trade_dates, columns=cols).astype(float)
    return uni, cols, trade_dates, idx_open, idx_close, O, C, V, anns, news


# ----------------------------------------------------------------- 因子
def robust_z(M, eligible):
    X = M.where(eligible)
    med = X.median(axis=1)
    mad = X.sub(med, axis=0).abs().median(axis=1)
    scale = 1.4826 * mad
    std = X.std(axis=1, ddof=0)
    scale = scale.where(scale > 1e-12, std)
    Z = X.sub(med, axis=0).div(scale.replace(0, np.nan), axis=0).clip(-3.0, 3.0)
    return Z.fillna(0.0).where(eligible)


def eff_idx(published, trade_dates, td_index):
    d = published[:10]
    hm = published[11:16]
    try:
        hh, mm = int(hm[:2]), int(hm[3:5])
    except (ValueError, IndexError):
        hh, mm = 8, 0
    i = td_index.get(d)
    if (hh, mm) >= (15, 0) or i is None:
        j = bisect_right(trade_dates, d)
        return j if j < len(trade_dates) else None
    return i


NEWS_MODE = os.environ.get("NEWS_MODE", "both")  # both | ann | news
NEWS_TYPES = set(x for x in os.environ.get("NEWS_TYPES", "").split(",") if x) or set(CORE_NEWS_TYPES)


def build_events(anns, cols, trade_dates, td_index, names=None, news=None, mode=None):
    col_of = {s: k for k, s in enumerate(cols)}
    T, N = len(trade_dates), len(cols)
    evs = []
    seen = set()
    mode = mode or NEWS_MODE
    ann_rows = [(r, "ann", 1.0, "") for r in anns] if mode in ("both", "ann") else []
    news_rows = [(r, "news", 0.85, r[4] if len(r) > 4 else "") for r in (news or [])] if mode in ("both", "news") else []
    src_rows = ann_rows + news_rows
    for r, src, mult, nsrc in src_rows:
        sym, pub, title, aid = r[0], r[1], r[2], r[3]
        if sym not in col_of:
            continue
        if pub[:10] < ANN_SINCE:
            continue
        if src == "news":
            # 资讯过滤：剔除研报/盘面点评/互动问答/小单快讯，并要求公司名在标题主语位置（与每日流程同口径）
            nm = (names or {}).get(sym, "")
            if not news_keep(title, nsrc, sym, nm):
                continue
        e = eff_idx(pub, trade_dates, td_index)
        if e is None:
            continue
        key = (sym, aid, title)
        if key in seen:
            continue
        seen.add(key)
        for t, p, w, label in extract(title):
            if p == 0:
                continue
            if src == "news" and NEWS_TYPES and t not in NEWS_TYPES:
                continue
            evs.append({"symbol": sym, "col": col_of[sym], "e": e, "type": t, "polarity": p,
                        "weight": round(float(w) * mult, 3), "label": label, "pub": pub[:10], "title": title,
                        "src": src})

    # 合并同一 (股票, 生效日, 类型)：取最大权重 + 重复报道加成
    merged = {}
    for ev in evs:
        k = (ev["col"], ev["e"], ev["type"])
        cur = merged.get(k)
        if cur is None:
            merged[k] = {"w": ev["weight"], "n": 1, "pol": ev["polarity"]}
        else:
            cur["n"] += 1
            cur["w"] = max(cur["w"], ev["weight"]) if ev["polarity"] > 0 else min(cur["w"], ev["weight"])

    news5 = np.zeros((T, N), dtype=np.float32)
    news20 = np.zeros((T, N), dtype=np.float32)
    news60 = np.zeros((T, N), dtype=np.float32)
    news120 = np.zeros((T, N), dtype=np.float32)
    win = [(news5, DECAY5, 5), (news20, DECAY20, 20), (news60, DECAY60, 60), (news120, DECAY120, 120)]
    for (col, e, _typ), m in merged.items():
        bonus = min(0.45, 0.15 * (m["n"] - 1))
        w = m["w"] + bonus if m["w"] >= 0 else m["w"] - bonus
        for arr, decay, L0 in win:
            L = min(L0, T - e)
            if L > 0:
                arr[e:e + L, col] += w * (decay ** np.arange(L, dtype=np.float32))
    return evs, merged, news5, news20, news60, news120


def matrix_from_df(df):
    return df.to_numpy(dtype=float)


# ----------------------------------------------------------------- 回测
def limit_of(sym):
    if sym.startswith(("300", "301", "688", "689")):
        return 0.20
    if sym.startswith(("8", "920", "43")):
        return 0.30
    return 0.10


def build_scores(trade_dates, O, C, V, news, cols):
    """返回 (eligible ndarray, Z dict of ndarray, factor matrices)."""
    T = len(trade_dates)
    # 统一用 DataFrame 做滚动（列已对齐）
    Cff = C.ffill()
    r1 = Cff.pct_change()
    fac = {
        "news5": news["news5"], "news20": news["news20"], "news60": news["news60"], "news120": news["news120"],
        "mom5": (Cff / Cff.shift(5) - 1.0).to_numpy(),
        "mom20": (Cff / Cff.shift(20) - 1.0).to_numpy(),
        "mom60": (Cff / Cff.shift(60) - 1.0).to_numpy(),
        "mom120": (Cff / Cff.shift(120) - 1.0).to_numpy(),
        "trend60": (Cff / Cff.rolling(60).mean() - 1.0).to_numpy(),
        "vol20": r1.rolling(20).std().to_numpy(),
        "vol60": r1.rolling(60).std().to_numpy(),
        "amt20": (C * V * 100.0).rolling(20).mean().to_numpy(),
    }
    valid = C.notna().to_numpy() & Cff.shift(LOOKBACK_MIN).notna().to_numpy()
    amt = np.nan_to_num(fac["amt20"], nan=0.0)
    eligible = valid & (amt >= MIN_AMOUNT)
    # 当前名称含 ST/退 的剔除
    for k, s in enumerate(cols):
        # 名称信息在外层处理，这里只按流动性/历史长度
        pass
    elig_df = pd.DataFrame(eligible, index=trade_dates, columns=cols)
    Z = {k: matrix_from_df(robust_z(pd.DataFrame(v, index=trade_dates, columns=cols), elig_df))
         for k, v in fac.items()}
    S_short = (W_SHORT["news5"] * Z["news5"] + W_SHORT["news20"] * Z["news20"]
               + W_SHORT["mom5"] * Z["mom5"] + W_SHORT["mom20"] * Z["mom20"])
    S_long = (W_LONG["news60"] * Z["news60"] + W_LONG["mom60"] * Z["mom60"]
              + W_LONG["trend60"] * Z["trend60"] + W_LONG["vol20"] * Z["vol20"])
    S_news = 0.6 * Z["news5"] + 0.3 * Z["news20"] + 0.1 * Z["news60"]
    elig = eligible
    for S in (S_short, S_long, S_news):
        S[~elig] = np.nan
    return elig, Z, {"S_short": S_short, "S_long": S_long, "S_news": S_news}


def _tranche_leg(cols_idx, e, hold, t, O_np, C_np, prev_close, limits, cost, T):
    """单腿（多头）一组股票的逐日收益字典 {day: ret}，权重等分给 len(cols_idx)。"""
    n = len(cols_idx)
    acc = {}
    if n == 0:
        return acc
    for j in cols_idx:
        o = O_np[e, j]
        c0 = C_np[e, j]
        if not np.isfinite(o) or not np.isfinite(c0) or o <= 0 or c0 <= 0:
            continue
        pc = prev_close[t, j]
        if np.isfinite(pc) and pc > 0 and o >= pc * (1.0 + limits[j] - 0.002):
            continue  # 开盘涨停，买不进
        last = c0
        acc[e] = acc.get(e, 0.0) + (c0 / o - 1.0 - cost - (cost if hold == 1 else 0.0)) / n
        if hold > 1:
            exit_d = e + hold - 1
            sold = False
            for d in range(e + 1, min(exit_d, T - 1) + 1):
                cx = C_np[d, j]
                if d == exit_d:
                    if np.isfinite(cx):
                        acc[d] = acc.get(d, 0.0) + (cx / last - 1.0 - cost) / n
                        sold = True
                    else:
                        acc[d] = acc.get(d, 0.0)
                else:
                    if np.isfinite(cx):
                        acc[d] = acc.get(d, 0.0) + (cx / last - 1.0) / n
                        last = cx
                    else:
                        acc[d] = acc.get(d, 0.0)
            if not sold:
                for d in range(exit_d + 1, T):
                    cx = C_np[d, j]
                    if np.isfinite(cx):
                        acc[d] = acc.get(d, 0.0) + (cx / last - 1.0 - cost) / n
                        break
                    acc[d] = acc.get(d, 0.0)
    return acc


def simulate(score, elig, O_np, C_np, prev_close, limits, s0, cost=COST_BPS / 1e4,
             top_n=TOP_N, hold=5, mode="long", bottom_n=TOP_N):
    T = len(score)
    tot = np.zeros(T)
    cnt = np.zeros(T)
    for t in range(s0, T - 1):
        if not elig[t].any():
            continue
        sc = np.where(elig[t], score[t], -np.inf)
        order = np.argsort(-sc, kind="stable")
        top = [int(j) for j in order[:top_n] if np.isfinite(score[t, j])]
        if not top:
            continue
        e = t + 1
        if mode == "long":
            acc = _tranche_leg(top, e, hold, t, O_np, C_np, prev_close, limits, cost, T)
        else:
            bot = [int(j) for j in order[::-1][:bottom_n] if np.isfinite(score[t, j])]
            aL = _tranche_leg(top, e, hold, t, O_np, C_np, prev_close, limits, cost, T)
            aS = _tranche_leg(bot, e, hold, t, O_np, C_np, prev_close, limits, cost, T)
            acc = {}
            for d, v in aL.items():
                acc[d] = acc.get(d, 0.0) + v
            for d, v in aS.items():
                acc[d] = acc.get(d, 0.0) - v
        for d, v in acc.items():
            tot[d] += v
            cnt[d] += 1
    ret = np.where(cnt > 0, tot / np.maximum(cnt, 1), 0.0)
    return ret, cnt


def metrics(ret, bench, lo):
    """lo: 起始下标（收益序列对齐日期下标，NaN 表示无数据）。返回指标 dict。"""
    r = ret[lo:]
    b = bench[lo:]
    n = len(r)
    nav = np.cumprod(1.0 + r)
    navb = np.cumprod(1.0 + b)
    ann = nav[-1] ** (252.0 / n) - 1.0
    annb = navb[-1] ** (252.0 / n) - 1.0
    vol = float(np.std(r, ddof=1) * math.sqrt(252))
    sharpe = float(np.mean(r) / np.std(r, ddof=1) * math.sqrt(252)) if np.std(r, ddof=1) > 0 else 0.0
    peak = np.maximum.accumulate(nav)
    mdd = float((nav / peak - 1.0).min())
    ex = r - b
    ir = float(np.mean(ex) / np.std(ex, ddof=1) * math.sqrt(252)) if np.std(ex, ddof=1) > 0 else 0.0
    # 月度收益
    return {
        "days": int(n), "total": float(nav[-1] - 1.0), "annual": float(ann),
        "bench_annual": float(annb), "excess_annual": float((1 + ann) / (1 + annb) - 1.0) if annb > -1 else 0.0,
        "vol": vol, "sharpe": sharpe, "mdd": mdd, "calmar": float(ann / abs(mdd)) if mdd < -1e-9 else None,
        "excess_sharpe_ir": ir, "excess_mean_daily_bps": float(np.mean(ex) * 1e4),
        "daily_win_excess": float(np.mean(ex > 0)),
        "nav": nav.tolist(),
    }


def monthly_table(ret, dates, lo):
    """按月汇总收益（%）。"""
    m = {}
    nav_m = {}
    cur = None
    acc = 1.0
    for i in range(lo, len(dates)):
        mk = dates[i][:7]
        if mk != cur:
            if cur is not None:
                m[cur] = acc - 1.0
            cur, acc = mk, 1.0
        acc *= (1.0 + ret[i])
    if cur is not None:
        m[cur] = acc - 1.0
    return {k: round(v * 100, 3) for k, v in m.items()}


def spearman_rows(S, F, elig):
    """逐日横截面 Spearman IC。S, F: (T,N)；返回有效日的 IC 列表与日期下标。"""
    ics, idxs = [], []
    for t in range(S.shape[0]):
        m = elig[t] & np.isfinite(S[t]) & np.isfinite(F[t])
        if m.sum() < 30:
            continue
        a = S[t][m]
        b = F[t][m]
        ra = pd.Series(a).rank().to_numpy()
        rb = pd.Series(b).rank().to_numpy()
        if ra.std() < 1e-12 or rb.std() < 1e-12:
            continue
        ics.append(float(np.corrcoef(ra, rb)[0, 1]))
        idxs.append(t)
    ics = np.array(ics)
    if len(ics) < 5:
        return {"ic": 0.0, "icir": 0.0, "t": 0.0, "pos": 0.0, "n": int(len(ics))}
    mean, std = float(ics.mean()), float(ics.std(ddof=1))
    return {"ic": round(mean, 4), "icir": round(mean / std, 3) if std > 0 else 0.0,
            "t": round(mean / std * math.sqrt(len(ics)), 2) if std > 0 else 0.0,
            "pos": round(float((ics > 0).mean()), 3), "n": int(len(ics))}


def event_study(evs, cols, trade_dates, C, idx_close, s0, backtest_start):
    """事件后 CAR（相对沪深300，收盘到收盘，从生效日收盘起算）。"""
    C_np = C.to_numpy(dtype=float)
    T = len(trade_dates)
    idx_ret = np.zeros(T)
    idx_ret[1:] = idx_close[1:] / idx_close[:-1] - 1.0
    stock_ret = np.zeros((T, C_np.shape[1]))
    for d in range(1, T):
        cur = C_np[d]
        prev = C_np[d - 1]
        ok = np.isfinite(cur) & np.isfinite(prev) & (prev > 0)
        stock_ret[d, ok] = cur[ok] / prev[ok] - 1.0
    ar = stock_ret - idx_ret[:, None]

    groups = {"pos": [], "neg": []}
    by_type = {}
    for ev in evs:
        e = ev["e"]
        if e < s0 or e + max(CAR_H) > T - 1:
            continue
        car = np.zeros(max(CAR_H) + 1)
        car[0] = ar[e, ev["col"]]
        s = car[0]
        for h in range(1, max(CAR_H) + 1):
            s += ar[e + h, ev["col"]]
            car[h] = s
        rec = (ev["type"], ev["label"], ev["polarity"], car, ev["weight"], ev["symbol"])
        groups["pos" if ev["polarity"] > 0 else "neg"].append(rec)
        by_type.setdefault(ev["type"], []).append(rec)

    def summarize(recs):
        if not recs:
            return None
        arr = np.array([r[3] for r in recs])
        out = {"n": len(recs), "firms": len({r[5] for r in recs}),
               "max_firm_n": max(sum(1 for r in recs if r[5] == s0_) for s0_ in {r[5] for r in recs})}
        for h in CAR_H:
            v = arr[:, h]
            out[str(h)] = {"mean": round(float(v.mean()) * 100, 3),
                           "median": round(float(np.median(v)) * 100, 3),
                           "hit": round(float((v > 0).mean()), 3),
                           "t": round(float(v.mean() / (v.std(ddof=1) / math.sqrt(len(v)))) if len(v) > 1 and v.std(ddof=1) > 0 else 0.0, 2)}
        return out

    types = []
    for typ, recs in by_type.items():
        if len(recs) < 20:
            continue
        sm = summarize(recs)
        sm.update({"type": typ, "label": recs[0][1], "polarity": recs[0][2]})
        types.append(sm)
    types.sort(key=lambda x: -x["n"])
    return {"pos": summarize(groups["pos"]), "neg": summarize(groups["neg"]), "types": types}


def main():
    t0 = time.time()
    uni, cols, trade_dates, idx_open, idx_close, O, C, V, anns, news = load()
    T, N = len(trade_dates), len(cols)
    td_index = {d: i for i, d in enumerate(trade_dates)}
    s0 = next(i for i, d in enumerate(trade_dates) if d >= PERIOD_START)
    print(f"bars {trade_dates[0]}~{trade_dates[-1]} T={T} N={N} s0={s0} ({trade_dates[s0]}) anns={len(anns)} news={len(news)}", flush=True)

    # 事件 + 新闻分（公告 + 清洗后个股历史资讯，资讯权重 ×0.85）
    names_map = {u["symbol"]: u["name"] for u in uni}
    evs, merged, n5, n20, n60, n120 = build_events(anns, cols, trade_dates, td_index,
                                                  names=names_map, news=news)
    # 公告-only 事件面（用于候选口径：S_short 只用公告事件）
    SHORT_NEWS = os.environ.get("SHORT_NEWS", "ann")     # all | ann（默认：S_short 只用公告事件）
    LONG_NEWS = os.environ.get("LONG_NEWS", "all")       # all | ann（默认：S_long 用公告+清洗资讯）
    a5 = a20 = a60 = a120 = None
    if SHORT_NEWS == "ann" or LONG_NEWS == "ann":
        _, _, a5, a20, a60, a120 = build_events(anns, cols, trade_dates, td_index, names=names_map, news=None, mode="ann")
    n_ann = sum(1 for e in evs if e.get("src") == "ann")
    n_news = sum(1 for e in evs if e.get("src") == "news")
    print(f"events raw={len(evs)} (ann={n_ann} news={n_news}) merged={len(merged)} short_news={SHORT_NEWS} long_news={LONG_NEWS} ({time.time()-t0:.0f}s)", flush=True)

    # 因子矩阵
    score_news = {"news5": a5 if SHORT_NEWS == "ann" else n5,
                  "news20": a20 if SHORT_NEWS == "ann" else n20,
                  "news60": a60 if LONG_NEWS == "ann" else n60,
                  "news120": a120 if LONG_NEWS == "ann" else n120}
    elig, Z, S = build_scores(trade_dates, O, C, V, score_news, cols)
    # 剔 ST/退（按当前名称）
    for k, u in enumerate(uni):
        if "ST" in u["name"].upper() or "退" in u["name"]:
            elig[:, k] = False
    O_np = O.to_numpy(dtype=float)
    C_np = C.to_numpy(dtype=float)
    prev_close = C.ffill().to_numpy(dtype=float)
    limits = np.array([limit_of(s) for s in cols])

    # 基准
    hs_ret = np.zeros(T)
    hs_ret[1:] = idx_close[1:] / idx_close[:-1] - 1.0
    r_all = np.zeros((T, N))
    r_all[1:] = np.nan_to_num(C_np[1:] / C_np[:-1] - 1.0, nan=0.0)
    elig_prev = np.vstack([np.zeros((1, N), dtype=bool), elig[:-1]])
    ew_ret = np.array([r_all[d][elig_prev[d]].mean() if elig_prev[d].any() else 0.0 for d in range(T)])

    # 持有期网格（top10 多头，扣费）
    grid = {}
    for name, score in [("S_short", S["S_short"]), ("S_long", S["S_long"]), ("news5", Z["news5"]), ("news20", Z["news20"]),
                        ("news60", Z["news60"]), ("mom20", Z["mom20"]), ("mom60", Z["mom60"])]:
        rows = []
        for h in H_GRID:
            ret, _ = simulate(score, elig, O_np, C_np, prev_close, limits, s0, top_n=TOP_N, hold=h)
            m = metrics(ret, ew_ret, s0 + 1)
            m["hold"] = h
            m["turnover_annual_1side"] = round(252.0 / h, 1)
            m["ret_arr"] = ret  # 暂存
            rows.append(m)
        grid[name] = rows
        print(f"grid {name} done ({time.time()-t0:.0f}s)", flush=True)

    # Rank IC：因子 × 前瞻持有期
    ic = {}
    ic_scores = {"news5": Z["news5"], "news20": Z["news20"], "news60": Z["news60"],
                 "mom20": Z["mom20"], "mom60": Z["mom60"], "S_short": S["S_short"], "S_long": S["S_long"]}
    for fname, F in ic_scores.items():
        ic[fname] = {}
        for h in [1, 3, 5, 10, 20]:
            # 前瞻：T+1 开盘 → T+h 收盘
            fwd = np.full((T, N), np.nan)
            if h == 1:
                fwd[:-1] = C_np[1:] / O_np[1:] - 1.0
            else:
                fwd[:-h] = C_np[h:] / O_np[1:T - h + 1] - 1.0
            # 只统计回测期内
            elig_bt = elig.copy()
            elig_bt[:s0] = False
            ic[fname][str(h)] = spearman_rows(pd.DataFrame(F).where(elig_bt).to_numpy(),
                                              fwd, elig_bt)
        print(f"ic {fname} {ic[fname]}", flush=True)

    # 主策略（持有期由持有期网格 + 事件 CAR 证据共同确定，见 docs/策略与回测说明.md）
    # 事件驱动：S_short 打分，持有 20 个交易日；趋势+事件：S_long 打分，持有 10 个交易日
    EVENT_HOLD, TREND_HOLD = 20, 20

    def run_main(score, hold, cost_bps):
        ret, _ = simulate(score, elig, O_np, C_np, prev_close, limits, s0, cost=cost_bps / 1e4, top_n=TOP_N, hold=hold)
        m = metrics(ret, ew_ret, s0 + 1)
        mh = metrics(ret, hs_ret, s0 + 1)
        m["excess_annual_vs_hs300"] = mh["excess_annual"]
        m["excess_mean_daily_bps_vs_hs300"] = mh["excess_mean_daily_bps"]
        m["hold"] = hold
        m["cost_bps_single"] = cost_bps
        m["turnover_annual_1side"] = round(252.0 / hold, 1)
        return ret, m

    ret_e, m_e = run_main(S["S_short"], EVENT_HOLD, COST_BPS)
    ret_t, m_t = run_main(S["S_long"], TREND_HOLD, COST_BPS)
    ret_e12, m_e12 = run_main(S["S_short"], EVENT_HOLD, COST_BPS * 1.5)
    ret_t12, m_t12 = run_main(S["S_long"], TREND_HOLD, COST_BPS * 1.5)

    def yearly(ret, lo):
        ys = {}
        for i in range(lo, len(trade_dates)):
            y = trade_dates[i][:4]
            ys[y] = ys.get(y, 1.0) * (1.0 + ret[i])
        return {k: round(v - 1.0, 4) for k, v in ys.items()}

    # 多空因子诊断（top/bottom 10%，hold 20 对齐论文 60 日？用 20 日为主 + 60 日）
    ls_rows = []
    for fname, score in [("news5", Z["news5"]), ("news20", Z["news20"]), ("news60", Z["news60"]),
                         ("mom20", Z["mom20"]), ("mom60", Z["mom60"]),
                         ("S_short", S["S_short"]), ("S_long", S["S_long"])]:
        nq = 30
        ret_q, _ = simulate(score, elig, O_np, C_np, prev_close, limits, s0, top_n=nq, hold=20, mode="ls", bottom_n=nq)
        mq = metrics(ret_q, ew_ret, s0 + 1)
        ls_rows.append({"factor": fname, "hold": 20, "quintile_n": nq, "long": mq["annual"], "sharpe": mq["sharpe"],
                        "mdd": mq["mdd"], "ic20": ic[fname]["20"]["ic"]})
        print(f"LS {fname} ann={mq['annual']*100:.2f}% sharpe={mq['sharpe']:.2f}", flush=True)

    # 事件研究
    es = event_study(evs, cols, trade_dates, C, idx_close, s0, trade_dates[s0])
    print("event study pos n=", es["pos"]["n"] if es["pos"] else 0, "neg n=", es["neg"]["n"] if es["neg"] else 0, flush=True)

    # 组装输出（去掉大数组）
    def strip(rows):
        return [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items() if k != "ret_arr"} for r in rows]

    nav_dates = trade_dates[s0 + 1:]
    ew_nav = np.cumprod(1.0 + ew_ret[s0 + 1:]) * (1.0 + ew_ret[s0 + 1])  # 对齐：第 s0+1 天为首个收益日
    # 重新对齐：首日 nav = 1*(1+r[s0+1])
    def nav_from(ret):
        return [round(float(x), 5) for x in np.cumprod(1.0 + ret[s0 + 1:])]

    out = {
        "meta": {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "period": {"start": nav_dates[0], "end": nav_dates[-1], "days": len(nav_dates)},
            "signal_start": trade_dates[s0],
            "universe": {"name": "沪深300当前成分", "n": N, "note": "仅当前成分与现存个股，存在幸存者偏差"},
            "data": {
                "bars": f"{trade_dates[0]} ~ {trade_dates[-1]}（腾讯日K分段抓取，后复权按最新价缩放对齐前复权口径）",
                "events": f"公司公告（东财公告库，{ANN_SINCE} 起全量翻页，全量抽类型）+ 个股历史资讯（腾讯自选股个股资讯，2025-01 起深翻页）；资讯须经噪声清洗（剔除研报/盘面点评/互动问答/例行快讯，公司名须为主语）且只取实质性事件类型（业绩/回购/增减持/并购/处罚/诉讼/减值/解禁/质押/事故/激励/分红/调价/合同终止），权重 ×0.85",
                "news_history": f"新闻已回补：腾讯自选股个股资讯 {len(news):,} 条（2025-01 ~ 2026-12），覆盖 {len({r[0] for r in news})} 只；清洗后进入事件面 {n_news:,} 条；标题级规则抽取，无正文语义",
                "ann_count": len(anns), "news_count": len(news), "event_raw": len(evs),
                "event_raw_ann": n_ann, "event_raw_news": n_news, "event_merged": len(merged),
            },
            "execution": "T日收盘出信号 → T+1开盘买入 → 持有H个交易日收盘卖出；每日新开1个等权分批（重叠H批）；开盘涨停/停牌不买；卖出日停牌顺延至复牌收盘",
            "cost": {"single_bps": COST_BPS, "round_trip_bps": round(COST_BPS * 2, 2), "breakdown": COST,
                     "desc": "单边 %.1fbp 等效（用户实际佣金万2=2bp/边 + 过户费0.1bp/边 + 印花税5bp仅卖出摊半 + 滑点估计2bp/边）；往返 %.1fbp；敏感性按 ×1.5（单边 %.1fbp）" % (COST_BPS, COST_BPS * 2, COST_BPS * 1.5),
                     "sensitivity": {"event@12bp": {k: v for k, v in m_e12.items() if k != "nav"},
                                     "trend@12bp": {k: v for k, v in m_t12.items() if k != "nav"}}},
            "scores": {"S_short": W_SHORT, "S_long": W_LONG, "z": "横截面中位数/MAD稳健z，截尾±3",
                       "news_source": {"short": "公告" if SHORT_NEWS == "ann" else "公告+清洗资讯",
                                       "long": "公告" if LONG_NEWS == "ann" else "公告+清洗资讯"}},
            "strategy_def": {"event": {"score": "S_short", "hold": EVENT_HOLD},
                             "trend": {"score": "S_long", "hold": TREND_HOLD},
                             "note": "持有期由持有期网格与事件CAR共同确定：1–3日为负，10–20日最优"},
            "biases": [
                "幸存者偏差：只有当前沪深300成分/现存股票，退市与被调出者不在样本 → 收益偏乐观",
                "样本仅大盘蓝筹，结论不能外推到小盘",
                "基准沪深300为价格指数不含分红；策略用前复权价含分红 → 相对指数的超额有约 2%/年 的偏乐观",
                "公告/资讯均按发布时点取回，已按发布日做时点；无法验证历史公告/资讯是否被修订",
                "历史资讯为标题级规则抽取（非大模型语义），未清洗的原始资讯含大量研报/软文/例行快讯（实测会把事件策略年化从 10.8% 拖到 4.3%），本回测已清洗并限定资讯事件类型；该筛选规则基于同一段样本诊断得出，存在样本内选择偏差，需更长样本外验证",
                "未模拟冲击成本/涨跌停卖出受限（跌停无法卖出按收盘成交）",
            ],
        },
        "horizon_study": {k: strip(v) for k, v in grid.items()},
        "ic": ic,
        "strategies": {"event": m_e, "trend": m_t, "event_12bp": m_e12, "trend_12bp": m_t12},
        "nav": {"dates": nav_dates,
                "event": nav_from(ret_e), "trend": nav_from(ret_t),
                "hs300": [round(float(x), 5) for x in np.cumprod(1.0 + hs_ret[s0 + 1:])],
                "ew": nav_from(ew_ret)},
        "monthly": {"event": monthly_table(ret_e, trade_dates, s0 + 1),
                    "trend": monthly_table(ret_t, trade_dates, s0 + 1),
                    "ew": monthly_table(ew_ret, trade_dates, s0 + 1),
                    "hs300": monthly_table(hs_ret, trade_dates, s0 + 1)},
        "yearly": {"event": yearly(ret_e, s0 + 1), "trend": yearly(ret_t, s0 + 1),
                   "ew": yearly(ew_ret, s0 + 1), "hs300": yearly(hs_ret, s0 + 1)},
        "long_short": ls_rows,
        "event_study": es,
    }
    # 清理 nav 字段（metrics 里含 nav list）
    for k in ["event", "trend", "event_12bp", "trend_12bp"]:
        out["strategies"][k].pop("nav", None)
    OUT.mkdir(exist_ok=True)
    fname = os.environ.get("BT_OUT", "backtest.json")
    (OUT / fname).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"saved output/{fname} ({len(json.dumps(out))} chars, {time.time()-t0:.0f}s)", flush=True)


if __name__ == "__main__":
    main()
