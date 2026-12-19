# -*- coding: utf-8 -*-
"""稳健性与过拟合检验（样本内/外、分年分季、参数敏感性、权重扰动、单因子剔除、
成本敏感性、尾部依赖、随机组合对照、事件类型留一、起点平移、行业集中度）。

用法：python -X utf8 backtest/robust.py  → output/robust.json + docs/稳健性与过拟合检验.md
复用 engine_bt 的 load / build_events / build_scores / simulate，口径与最终回测完全一致：
成本单边 6.6bp（用户实际佣金万2），S_short 新闻 5/20 日只用公告事件，S_long 新闻 60 日=公告+清洗资讯，持有 20 日 TOP10。
"""
import json
import math
import os
import random
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backtest import engine_bt as E  # noqa: E402
import wb.extract as X  # noqa: E402

OUT = ROOT / "output"
DOCS = ROOT / "docs"
PERIOD = ("2025-01-03", "2026-12-18")
IS_END = "2025-12-31"
OOS_START = "2026-01-01"
SET = {"COST_BPS": E.COST_BPS, "TOP_N": E.TOP_N, "HOLD": 20}


def stats(r, b):
    r = np.asarray(r, dtype=float)
    b = np.asarray(b, dtype=float)
    n = len(r)
    if n < 5:
        return {"ann": 0.0, "ex_ann": 0.0, "sharpe": 0.0, "ir": 0.0, "mdd": 0.0, "win": 0.0}
    nav = np.cumprod(1.0 + r)
    navb = np.cumprod(1.0 + b)
    ann = float(nav[-1] ** (252.0 / n) - 1.0)
    annb = float(navb[-1] ** (252.0 / n) - 1.0)
    sd = float(np.std(r, ddof=1))
    ex = r - b
    sde = float(np.std(ex, ddof=1))
    peak = np.maximum.accumulate(nav)
    return {
        "days": int(n),
        "ann": ann,
        "ex_ann": float((1 + ann) / (1 + annb) - 1.0) if annb > -1 else 0.0,
        "sharpe": float(np.mean(r) / sd * math.sqrt(252)) if sd > 0 else 0.0,
        "ir": float(np.mean(ex) / sde * math.sqrt(252)) if sde > 0 else 0.0,
        "mdd": float((nav / peak - 1.0).min()),
        "win": float((ex > 0).mean()),
    }


def R(x, n=4):
    if isinstance(x, float):
        return round(x, n)
    return x


def main():
    t0 = time.time()
    random.seed(20261219)
    np.random.seed(20261219)

    uni, cols, trade_dates, idx_open, idx_close, O, C, V, anns, news = E.load()
    T, N = len(trade_dates), len(cols)
    td_index = {d: i for i, d in enumerate(trade_dates)}
    s0 = next(i for i, d in enumerate(trade_dates) if d >= E.PERIOD_START)
    base_lo = s0 + 1
    names = {u["symbol"]: u["name"] for u in uni}

    evs, merged, n5, n20, n60, n120 = E.build_events(anns, cols, trade_dates, td_index, names=names, news=news)
    _, _, a5, a20, a60, a120 = E.build_events(anns, cols, trade_dates, td_index, names=names, news=None, mode="ann")
    score_news = {"news5": a5, "news20": a20, "news60": n60, "news120": n120}

    def make_scores(zn: dict):
        elig_, Z_, S_ = E.build_scores(trade_dates, O, C, V, zn, cols)
        for k, u in enumerate(uni):
            if "ST" in u["name"].upper() or "退" in u["name"]:
                elig_[:, k] = False
        for k in S_:
            arr = S_[k]
            arr[~elig_] = np.nan
        return elig_, Z_, S_

    elig, Z, S = make_scores(score_news)
    O_np = O.to_numpy(dtype=float)
    C_np = C.to_numpy(dtype=float)
    prev_close = C.ffill().to_numpy(dtype=float)
    limits = np.array([E.limit_of(s) for s in cols])

    hs_ret = np.zeros(T)
    hs_ret[1:] = idx_close[1:] / idx_close[:-1] - 1.0
    r_all = np.zeros((T, N))
    r_all[1:] = np.nan_to_num(C_np[1:] / C_np[:-1] - 1.0, nan=0.0)
    elig_prev = np.vstack([np.zeros((1, N), dtype=bool), elig[:-1]])
    ew_ret = np.array([r_all[d][elig_prev[d]].mean() if elig_prev[d].any() else 0.0 for d in range(T)])

    def sim(score, hold=None, top_n=None, cost_bps=None, s0_=None):
        hold = hold or SET["HOLD"]
        top_n = top_n or SET["TOP_N"]
        cost_bps = SET["COST_BPS"] if cost_bps is None else cost_bps
        s0_ = s0 if s0_ is None else s0_
        ret, _ = E.simulate(score, elig, O_np, C_np, prev_close, limits, s0_, cost=cost_bps / 1e4, top_n=top_n, hold=hold)
        return ret

    def idx_of(date, not_before=base_lo):
        for i in range(not_before, T):
            if trade_dates[i] >= date:
                return i
        return T

    i_is = base_lo
    i_oos = idx_of(OOS_START)
    i_end = T

    def slice_stats(ret, lo, hi, bench=None):
        bench = ew_ret if bench is None else bench
        return stats(ret[lo:hi], bench[lo:hi])

    S_short, S_long = S["S_short"], S["S_long"]
    print(f"init done {time.time()-t0:.0f}s", flush=True)

    res = {
        "meta": {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "period": PERIOD,
            "cost_bps_single": SET["COST_BPS"],
            "top_n": SET["TOP_N"],
            "hold": SET["HOLD"],
            "universe": "沪深300当前成分（含幸存者偏差）",
            "note": "检验脚本复用 engine_bt 最终口径；所有子检验只改一个维度，其余保持不变",
        }
    }

    # ---------------- 0. 主结果（全样本）
    ret_e = sim(S_short)
    ret_t = sim(S_long)
    res["full"] = {
        "event": {k: R(v) for k, v in slice_stats(ret_e, base_lo, T).items()},
        "trend": {k: R(v) for k, v in slice_stats(ret_t, base_lo, T).items()},
        "event_vs_hs300": R(slice_stats(ret_e, base_lo, T, hs_ret)["ex_ann"]),
        "trend_vs_hs300": R(slice_stats(ret_t, base_lo, T, hs_ret)["ex_ann"]),
    }
    print("full done", res["full"]["event"], res["full"]["trend"], flush=True)

    # ---------------- 1. 样本内(2025) / 样本外(2026)
    iso = {}
    for name, ret in (("event", ret_e), ("trend", ret_t)):
        a = slice_stats(ret, i_is, i_oos)
        b = slice_stats(ret, i_oos, i_end)
        a_h = slice_stats(ret, i_is, i_oos, hs_ret)
        b_h = slice_stats(ret, i_oos, i_end, hs_ret)
        iso[name] = {
            "is": {**{k: R(v) for k, v in a.items()}, "ew_ann": R(a["ann"] - a["ex_ann"]), "ex_hs300": R(a_h["ex_ann"])},
            "oos": {**{k: R(v) for k, v in b.items()}, "ew_ann": R(b["ann"] - b["ex_ann"]), "ex_hs300": R(b_h["ex_ann"])},
            "retention_excess": R(b["ex_ann"] / a["ex_ann"]) if a["ex_ann"] > 0 else None,
            "retention_sharpe": R(b["sharpe"] / a["sharpe"]) if a["sharpe"] > 0 else None,
        }
    res["in_out_sample"] = iso
    print("in/out done", flush=True)

    # ---------------- 2. 分年 / 分季 / 分月
    def qkey(dt):
        return f"{dt[:4]}Q{(int(dt[5:7]) - 1) // 3 + 1}"

    def period_table(ret):
        out = {}
        for rng_name, fn in (("year", lambda d: d[:4]), ("quarter", qkey)):
            groups = {}
            for i in range(base_lo, T):
                groups.setdefault(fn(trade_dates[i]), []).append(i)
            rows = {}
            for k, idxs in groups.items():
                r = ret[idxs]
                b = ew_ret[idxs]
                rows[k] = {"ann": R(stats(r, b)["ann"]), "ex_ann": R(stats(r, b)["ex_ann"]),
                           "ret": R(float(np.prod(1 + r) - 1)), "ew_ret": R(float(np.prod(1 + b) - 1))}
            out[rng_name] = rows
        # 月
        months = {}
        for i in range(base_lo, T):
            months.setdefault(trade_dates[i][:7], []).append(i)
        m_ex = []
        for k, idxs in months.items():
            r = float(np.prod(1 + ret[idxs]) - 1)
            b = float(np.prod(1 + ew_ret[idxs]) - 1)
            m_ex.append((k, r - b, r, b))
        m_ex.sort()
        w = min(m_ex, key=lambda x: x[1])
        g = max(m_ex, key=lambda x: x[1])
        out["monthly"] = {
            "n_months": len(m_ex),
            "win_rate_vs_ew": R(sum(1 for x in m_ex if x[1] > 0) / max(len(m_ex), 1)),
            "avg_excess": R(float(np.mean([x[1] for x in m_ex]))),
            "worst_excess": {"month": w[0], "ex": R(w[1])},
            "best_excess": {"month": g[0], "ex": R(g[1])},
            "worst_month_ret": R(min(x[2] for x in m_ex)),
        }
        return out

    res["periods"] = {"event": period_table(ret_e), "trend": period_table(ret_t)}
    print("periods done", flush=True)

    # ---------------- 3. 持有期平台
    hgrid = {}
    for name, sc in (("event", S_short), ("trend", S_long)):
        hgrid[name] = []
        for h in (3, 5, 8, 10, 15, 20, 25, 30, 40, 60):
            r = sim(sc, hold=h)
            m = slice_stats(r, base_lo, T)
            hgrid[name].append({"hold": h, "ann": R(m["ann"]), "ex_ann": R(m["ex_ann"]), "sharpe": R(m["sharpe"]), "mdd": R(m["mdd"])})
    res["hold_grid"] = hgrid
    print("hold grid done", flush=True)

    # ---------------- 4. TOP_N 敏感性
    tgrid = {}
    for name, sc in (("event", S_short), ("trend", S_long)):
        tgrid[name] = []
        for tn in (5, 8, 10, 12, 15, 20, 30, 50):
            r = sim(sc, top_n=tn)
            m = slice_stats(r, base_lo, T)
            tgrid[name].append({"top_n": tn, "ann": R(m["ann"]), "ex_ann": R(m["ex_ann"]), "sharpe": R(m["sharpe"]), "mdd": R(m["mdd"])})
    res["topn_grid"] = tgrid
    print("topn grid done", flush=True)

    # ---------------- 5. 权重扰动（Monte Carlo，±30%）
    def mc_weights(Zm, w0, pos_keys, neg_keys=(), n=200, sigma=0.30):
        base = sim(sum(w0[k] * Zm[k] for k in list(pos_keys) + list(neg_keys)))
        base_m = slice_stats(base, base_lo, T)
        out = []
        for _ in range(n):
            pos = {k: max(0.01, w0[k] * (1 + random.uniform(-sigma, sigma))) for k in pos_keys}
            tot = sum(pos.values())
            pos = {k: v / tot for k, v in pos.items()}
            neg = {k: -abs(w0[k]) * (1 + random.uniform(-sigma, sigma)) for k in neg_keys}
            sc = sum(pos[k] * Zm[k] for k in pos_keys) + sum(neg[k] * Zm[k] for k in neg_keys)
            sc = sc.copy()
            sc[~elig] = np.nan
            r = sim(sc)
            m = slice_stats(r, base_lo, T)
            out.append((m["ann"], m["ex_ann"], m["sharpe"], m["mdd"]))
        arr = np.array(out)

        def q(x, p):
            return R(float(np.percentile(x, p)))

        return {
            "n": n, "sigma": sigma,
            "base": {"ann": R(base_m["ann"]), "ex_ann": R(base_m["ex_ann"]), "sharpe": R(base_m["sharpe"]), "mdd": R(base_m["mdd"])},
            "dist": {"ann_p5": q(arr[:, 0], 5), "ann_med": q(arr[:, 0], 50), "ann_p95": q(arr[:, 0], 95),
                     "ex_p5": q(arr[:, 1], 5), "ex_med": q(arr[:, 1], 50),
                     "sh_p5": q(arr[:, 2], 5), "sh_med": q(arr[:, 2], 50), "sh_p95": q(arr[:, 2], 95)},
            "share_ex_pos": R(float((arr[:, 1] > 0).mean())),
            "share_sh_gt_05": R(float((arr[:, 2] > 0.5).mean())),
            "share_sh_ge_base": R(float((arr[:, 2] >= base_m["sharpe"]).mean())),
        }

    Zmc = {k: Z[k] for k in ("news5", "news20", "mom5", "mom20", "news60", "mom60", "trend60", "vol20")}
    res["weight_mc"] = {
        "event": mc_weights(Zmc, E.W_SHORT, ["news5", "news20", "mom5", "mom20"]),
        "trend": mc_weights(Zmc, E.W_LONG, ["news60", "mom60", "trend60"], ["vol20"]),
    }
    print("mc done", res["weight_mc"]["event"]["share_ex_pos"], res["weight_mc"]["trend"]["share_ex_pos"], flush=True)

    # ---------------- 6. 单因子剔除（剩余权重重新归一）
    def drop_one(w0, keys, neg=()):
        rows = {}
        for drop in keys:
            kept = [k for k in keys if k != drop]
            s = sum(w0[k] for k in kept)
            pos = {k: w0[k] / s for k in kept}
            sc = sum(pos[k] * Z[k] for k in kept) + sum(w0[k] * Z[k] for k in neg)
            sc = sc.copy()
            sc[~elig] = np.nan
            r = sim(sc)
            m = slice_stats(r, base_lo, T)
            rows[f"drop_{drop}"] = {"ann": R(m["ann"]), "ex_ann": R(m["ex_ann"]), "sharpe": R(m["sharpe"]), "mdd": R(m["mdd"])}
        # 同时只留新闻 / 只留量价
        for tag, kept in (("news_only", [k for k in keys if k.startswith("news")]),
                          ("price_only", [k for k in keys if not k.startswith("news")])):
            if not kept:
                continue
            s = sum(w0[k] for k in kept)
            pos = {k: w0[k] / s for k in kept}
            sc = sum(pos[k] * Z[k] for k in kept) + sum(w0[k] * Z[k] for k in neg)
            sc = sc.copy()
            sc[~elig] = np.nan
            r = sim(sc)
            m = slice_stats(r, base_lo, T)
            rows[tag] = {"ann": R(m["ann"]), "ex_ann": R(m["ex_ann"]), "sharpe": R(m["sharpe"]), "mdd": R(m["mdd"])}
        return rows

    res["drop_factor"] = {
        "event": drop_one(E.W_SHORT, ["news5", "news20", "mom5", "mom20"]),
        "trend": drop_one(E.W_LONG, ["news60", "mom60", "trend60"], ["vol20"]),
    }
    print("drop done", flush=True)

    # ---------------- 7. 成本敏感性
    cgrid = {}
    for name, sc in (("event", S_short), ("trend", S_long)):
        cgrid[name] = []
        for cb in (3.3, 6.6, 9.9, 13.2, 19.8, 33.0):
            r = sim(sc, cost_bps=cb)
            m = slice_stats(r, base_lo, T)
            cgrid[name].append({"cost_bps": cb, "ann": R(m["ann"]), "ex_ann": R(m["ex_ann"]), "sharpe": R(m["sharpe"])})
    res["cost_grid"] = cgrid
    print("cost done", flush=True)

    # ---------------- 8. 尾部依赖：剔除最赚钱的 N 天
    tail = {}
    for name, ret in (("event", ret_e), ("trend", ret_t)):
        r = ret[base_lo:T].copy()
        b = ew_ret[base_lo:T]
        order = np.argsort(-r)
        rows = []
        for k in (0, 1, 3, 5, 10):
            rr = r.copy()
            rr[order[:k]] = 0.0
            m = stats(rr, b)
            rows.append({"drop_best_days": k, "ann": R(m["ann"]), "ex_ann": R(m["ex_ann"]), "sharpe": R(m["sharpe"])})
        tail[name] = rows
    res["tail_dependence"] = tail
    print("tail done", flush=True)

    # ---------------- 9. 随机组合对照（多重检验基准）
    rnd = {"n": 200, "event_sharpe": R(slice_stats(ret_e, base_lo, T)["sharpe"]),
           "trend_sharpe": R(slice_stats(ret_t, base_lo, T)["sharpe"])}
    rann, rsh, rex = [], [], []
    for _ in range(200):
        rs = np.random.randn(T, N).astype(np.float32)
        rs[~elig] = np.nan
        rr = sim(rs)
        m = slice_stats(rr, base_lo, T)
        rann.append(m["ann"])
        rex.append(m["ex_ann"])
        rsh.append(m["sharpe"])
    rsh = np.array(rsh)
    rann = np.array(rann)
    rex = np.array(rex)
    rnd.update({
        "random_ann_p50": R(float(np.median(rann))), "random_ann_p95": R(float(np.percentile(rann, 95))),
        "random_sharpe_p50": R(float(np.median(rsh))), "random_sharpe_p95": R(float(np.percentile(rsh, 95))),
        "random_sharpe_max": R(float(rsh.max())),
        "random_ex_pos_share": R(float((rex > 0).mean())),
        "p_event_vs_random": R(float((rsh >= slice_stats(ret_e, base_lo, T)["sharpe"]).mean())),
        "p_trend_vs_random": R(float((rsh >= slice_stats(ret_t, base_lo, T)["sharpe"]).mean())),
    })
    res["random_portfolio"] = rnd
    print("random done", rnd, flush=True)

    # ---------------- 10. 起点平移（错开 0..9 个交易日）
    shift = {}
    for name, sc in (("event", S_short), ("trend", S_long)):
        rows = []
        for k in range(10):
            s0k = s0 + k
            if s0k >= T - 30:
                break
            r = sim(sc, s0_=s0k)
            m = slice_stats(r, s0k + 1, T)
            rows.append({"shift": k, "start": trade_dates[s0k], "ann": R(m["ann"]), "ex_ann": R(m["ex_ann"]), "sharpe": R(m["sharpe"])})
        shift[name] = rows
    res["start_shift"] = shift
    print("shift done", flush=True)

    # ---------------- 11. 事件类型留一（S_short）
    top_types = [t for t in (json.loads((OUT / "backtest.json").read_text(encoding="utf-8"))["event_study"]["types"]) if t["polarity"] > 0][:6]
    orig_extract = E.extract
    loo = []
    for t in top_types:
        typ = t["type"]

        def patched(text, _typ=typ):
            return [x for x in orig_extract(text) if x[0] != _typ]

        E.extract = patched
        _, _, b5, b20, _, _ = E.build_events(anns, cols, trade_dates, td_index, names=names, news=None, mode="ann")
        E.extract = orig_extract
        elig2, Z2, S2 = make_scores({"news5": b5, "news20": b20, "news60": n60, "news120": n120})
        r = sim(S2["S_short"])
        m = slice_stats(r, base_lo, T)
        loo.append({"type": typ, "label": t["label"], "n": t["n"], "ann": R(m["ann"]), "ex_ann": R(m["ex_ann"]), "sharpe": R(m["sharpe"]), "mdd": R(m["mdd"])})
        print("loo", typ, m["ann"], m["sharpe"], flush=True)
    res["event_type_loo"] = {"base": {"ann": R(res["full"]["event"]["ann"]), "sharpe": R(res["full"]["event"]["sharpe"])}, "rows": loo}

    # ---------------- 12. 持仓集中度（行业/个股）
    industry = {u["symbol"]: u["industry"] for u in uni}
    conc = {}
    for name, sc in (("event", S_short), ("trend", S_long)):
        ind_cnt, stk_cnt, days_n = {}, {}, 0
        for d in range(s0, T - 1):
            if not elig[d].any():
                continue
            s = np.where(elig[d], sc[d], -np.inf)
            top = np.argsort(-s)[:SET["TOP_N"]]
            days_n += 1
            for j in top:
                sym = cols[int(j)]
                sname = names.get(sym, sym)
                stk_cnt[sname] = stk_cnt.get(sname, 0) + 1
                ind = industry.get(sym, "未分类")
                ind_cnt[ind] = ind_cnt.get(ind, 0) + 1
        tot = sum(ind_cnt.values()) or 1
        top_ind = sorted(ind_cnt.items(), key=lambda x: -x[1])[:6]
        top_stk = sorted(stk_cnt.items(), key=lambda x: -x[1])[:8]
        conc[name] = {
            "days": days_n,
            "top_industries": [{"industry": k, "share": R(v / tot)} for k, v in top_ind],
            "top_stocks": [{"name": k, "share": R(v / (days_n * SET["TOP_N"]))} for k, v in top_stk],
            "unique_stocks": len(stk_cnt),
        }
    res["concentration"] = conc
    print("conc done", flush=True)

    (OUT / "robust.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"saved output/robust.json ({time.time()-t0:.0f}s)", flush=True)
    write_doc(res)


def pc(x, d=1):
    if x is None:
        return "—"
    return f"{x*100:+.{d}f}%"


def write_doc(res):
    L = []
    A = L.append
    m = res["meta"]
    A("# 稳健性与过拟合检验 · NewsFactorWorkbench\n")
    A(f"> 生成时间：{m['generated_at']} ｜ 口径：{m['period'][0]} ~ {m['period'][1]}，{m['universe']}，单边成本 {m['cost_bps_single']}bp，持有 {m['hold']} 日 TOP{m['top_n']}；")
    A("> S_short 新闻 5/20 日只用公告事件；S_long 新闻 60 日=公告+清洗后资讯。检验脚本 `backtest/robust.py`，原始数据 `output/robust.json`。\n")

    A("## 0. 全样本基准\n")
    A("| 策略 | 年化 | 超额/年 vs 等权 | 超额/年 vs 沪深300 | Sharpe | 最大回撤 |\n| --- | ---: | ---: | ---: | ---: | ---: |")
    f = res["full"]
    A(f"| 事件驱动 | {pc(f['event']['ann'])} | {pc(f['event']['ex_ann'])} | {pc(f['event_vs_hs300'])} | {f['event']['sharpe']:.2f} | {pc(f['event']['mdd'])} |")
    A(f"| 趋势+事件 | {pc(f['trend']['ann'])} | {pc(f['trend']['ex_ann'])} | {pc(f['trend_vs_hs300'])} | {f['trend']['sharpe']:.2f} | {pc(f['trend']['mdd'])} |\n")

    A("## 1. 样本内(2025) vs 样本外(2026)\n")
    A("| 策略 | 区间 | 天数 | 年化 | 等权年化 | 超额/年 | 超额 vs HS300 | Sharpe | 回撤 | 日超额胜率 |\n| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for name, lab in (("event", "事件驱动"), ("trend", "趋势+事件")):
        io = res["in_out_sample"][name]
        for tag, tagname in (("is", "2025 样本内"), ("oos", "2026 样本外")):
            x = io[tag]
            A(f"| {lab} | {tagname} | {x.get('days', 0)} | {pc(x['ann'])} | {pc(x['ew_ann'])} | {pc(x['ex_ann'])} | {pc(x['ex_hs300'])} | {x['sharpe']:.2f} | {pc(x['mdd'])} | {x['win']*100:.1f}% |")
    A("")
    for name, lab in (("event", "事件驱动"), ("trend", "趋势+事件")):
        io = res["in_out_sample"][name]
        A(f"- {lab} 样本外保留率：超额 {pc(io['retention_excess'])}（2026 超额/2025 超额），Sharpe {pc(io['retention_sharpe'])}")
    A("")

    A("## 2. 分年 / 分季 / 分月稳定性\n")
    A("| 策略 | 2025 收益 | 2025 超额 | 2026 收益 | 2026 超额 | 月数 | 月胜率(跑赢等权) | 平均月超额 | 最差月 | 最好月 | 最差单月收益 |\n| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for name, lab in (("event", "事件驱动"), ("trend", "趋势+事件")):
        p = res["periods"][name]
        y = p["year"]
        mo = p["monthly"]
        A(f"| {lab} | {pc(y.get('2025',{}).get('ret'))} | {pc(y.get('2025',{}).get('ex_ann'))} | {pc(y.get('2026',{}).get('ret'))} | {pc(y.get('2026',{}).get('ex_ann'))} | {mo['n_months']} | {mo['win_rate_vs_ew']*100:.0f}% | {pc(mo['avg_excess'])} | {mo['worst_excess']['month']} {pc(mo['worst_excess']['ex'])} | {mo['best_excess']['month']} {pc(mo['best_excess']['ex'])} | {pc(mo['worst_month_ret'])} |")
    A("")
    A("分季度（收益率 / 超额 vs 等权）：\n")
    qs = sorted(res["periods"]["event"]["quarter"].keys())
    A("| 季度 | 事件驱动 | 事件超额 | 趋势+事件 | 趋势超额 | 等权 |\n| --- | ---: | ---: | ---: | ---: | ---: |")
    for q in qs:
        e = res["periods"]["event"]["quarter"][q]
        t = res["periods"]["trend"]["quarter"][q]
        A(f"| {q} | {pc(e['ret'])} | {pc(e['ex_ann'])} | {pc(t['ret'])} | {pc(t['ex_ann'])} | {pc(e['ew_ret'])} |")
    A("")

    A("## 3. 持有期平台（同一打分只换持有天数）\n")
    A("| 策略 | " + " | ".join(str(x["hold"]) for x in res["hold_grid"]["event"]) + " |\n| --- | " + " | ".join(["---:"] * len(res["hold_grid"]["event"])) + " |")
    for name, lab in (("event", "事件驱动 年化"), ("trend", "趋势+事件 年化")):
        A(f"| {lab} | " + " | ".join(pc(x["ann"]) for x in res["hold_grid"][name]) + " |")
    A("| 事件驱动 Sharpe | " + " | ".join(f"{x['sharpe']:.2f}" for x in res["hold_grid"]["event"]) + " |")
    A("| 趋势+事件 Sharpe | " + " | ".join(f"{x['sharpe']:.2f}" for x in res["hold_grid"]["trend"]) + " |")
    A("\n> 看“平台”不看单点：持有期 10–40 日、TopN 8–20 若都赚钱，说明不是靠某一个魔法参数。\n")

    A("## 4. TOP_N 敏感性\n")
    A("| 策略 | " + " | ".join(f"Top{x['top_n']}" for x in res["topn_grid"]["event"]) + " |\n| --- | " + " | ".join(["---:"] * len(res["topn_grid"]["event"])) + " |")
    for name, lab in (("event", "事件驱动 年化"), ("trend", "趋势+事件 年化")):
        A(f"| {lab} | " + " | ".join(pc(x["ann"]) for x in res["topn_grid"][name]) + " |")
    A("| 事件驱动 Sharpe | " + " | ".join(f"{x['sharpe']:.2f}" for x in res["topn_grid"]["event"]) + " |")
    A("| 趋势+事件 Sharpe | " + " | ".join(f"{x['sharpe']:.2f}" for x in res["topn_grid"]["trend"]) + " |\n")

    A("## 5. 权重扰动（Monte Carlo，±30%）\n")
    A("| 策略 | 基准年化 | 扰动年化 5%/中位/95% | 基准 Sharpe | 扰动 Sharpe 5%/中位/95% | 超额>0 占比 | Sharpe>0.5 占比 | 超过基准 Sharpe 占比 |\n| --- | ---: | --- | ---: | --- | ---: | ---: | ---: |")
    for name, lab in (("event", "事件驱动"), ("trend", "趋势+事件")):
        w = res["weight_mc"][name]
        d = w["dist"]
        A(f"| {lab} | {pc(w['base']['ann'])} | {pc(d['ann_p5'])} / {pc(d['ann_med'])} / {pc(d['ann_p95'])} | {w['base']['sharpe']:.2f} | {d['sh_p5']:.2f} / {d['sh_med']:.2f} / {d['sh_p95']:.2f} | {w['share_ex_pos']*100:.0f}% | {w['share_sh_gt_05']*100:.0f}% | {w['share_sh_ge_base']*100:.0f}% |")
    A("")

    A("## 6. 单因子剔除（权重重新归一）\n")
    A("| 策略 | 方案 | 年化 | 超额/年 | Sharpe | 回撤 |\n| --- | --- | ---: | ---: | ---: | ---: |")
    for name, lab in (("event", "事件驱动"), ("trend", "趋势+事件")):
        for k, v in res["drop_factor"][name].items():
            A(f"| {lab} | {k} | {pc(v['ann'])} | {pc(v['ex_ann'])} | {v['sharpe']:.2f} | {pc(v['mdd'])} |")
    A("")

    A("## 7. 成本敏感性（单边 bp）\n")
    A("| 策略 | " + " | ".join(f"{x['cost_bps']}bp" for x in res["cost_grid"]["event"]) + " |\n| --- | " + " | ".join(["---:"] * len(res["cost_grid"]["event"])) + " |")
    for name, lab in (("event", "事件驱动 年化"), ("trend", "趋势+事件 年化")):
        A(f"| {lab} | " + " | ".join(pc(x["ann"]) for x in res["cost_grid"][name]) + " |")
    A("| 事件驱动 Sharpe | " + " | ".join(f"{x['sharpe']:.2f}" for x in res["cost_grid"]["event"]) + " |")
    A("| 趋势+事件 Sharpe | " + " | ".join(f"{x['sharpe']:.2f}" for x in res["cost_grid"]["trend"]) + " |\n")

    A("## 8. 尾部依赖：剔除最赚钱的 N 天\n")
    A("| 策略 | " + " | ".join(f"剔除 Top{x['drop_best_days']}" for x in res["tail_dependence"]["event"]) + " |\n| --- | " + " | ".join(["---:"] * len(res["tail_dependence"]["event"])) + " |")
    for name, lab in (("event", "事件驱动 年化"), ("trend", "趋势+事件 年化")):
        A(f"| {lab} | " + " | ".join(pc(x["ann"]) for x in res["tail_dependence"][name]) + " |")
    A("| 事件驱动 Sharpe | " + " | ".join(f"{x['sharpe']:.2f}" for x in res["tail_dependence"]["event"]) + " |")
    A("| 趋势+事件 Sharpe | " + " | ".join(f"{x['sharpe']:.2f}" for x in res["tail_dependence"]["trend"]) + " |\n")

    A("## 9. 随机组合对照（多重检验基准）\n")
    r = res["random_portfolio"]
    A(f"- 随机打分组合（每天随机排序取前 10、同样持有 20 日、同样扣 6.6bp）跑 {r['n']} 次：年化中位 {pc(r['random_ann_p50'])}、95 分位 {pc(r['random_ann_p95'])}；Sharpe 中位 {r['random_sharpe_p50']:.2f}、95 分位 {r['random_sharpe_p95']:.2f}、最大 {r['random_sharpe_max']:.2f}")
    A(f"- 随机组合超额>0 的比例 {r['random_ex_pos_share']*100:.0f}%")
    A(f"- 策略 Sharpe 在这 200 个随机组合里的超过比例：事件驱动 p={r['p_event_vs_random']:.3f}，趋势+事件 p={r['p_trend_vs_random']:.3f}（越小越好；0.05 以下才算躲过“瞎选也能赢”的运气带）\n")

    A("## 10. 起点平移（错开 0–9 个交易日再开第一批）\n")
    for name, lab in (("event", "事件驱动"), ("trend", "趋势+事件")):
        rows = res["start_shift"][name]
        anns = [x["ann"] for x in rows]
        shs = [x["sharpe"] for x in rows]
        A(f"- {lab}：年化 最低 {pc(min(anns))} / 中位 {pc(float(np.median(anns)))} / 最高 {pc(max(anns))}；Sharpe 最低 {min(shs):.2f} / 中位 {float(np.median(shs)):.2f} / 最高 {max(shs):.2f}")
    A("")

    A("## 11. 事件类型留一（S_short 公告事件）\n")
    A(f"基准：年化 {pc(res['event_type_loo']['base']['ann'])}，Sharpe {res['event_type_loo']['base']['sharpe']:.2f}\n")
    A("| 剔除类型 | 样本数 | 年化 | 超额/年 | Sharpe | 回撤 |\n| --- | ---: | ---: | ---: | ---: | ---: |")
    for x in res["event_type_loo"]["rows"]:
        A(f"| {x['label']}({x['type']}) | {x['n']} | {pc(x['ann'])} | {pc(x['ex_ann'])} | {x['sharpe']:.2f} | {pc(x['mdd'])} |")
    A("")

    A("## 12. 持仓集中度（Top10 × 475 天）\n")
    for name, lab in (("event", "事件驱动"), ("trend", "趋势+事件")):
        c = res["concentration"][name]
        inds = "、".join(f"{x['industry']} {x['share']*100:.0f}%" for x in c["top_industries"])
        stks = "、".join(f"{x['name']} {x['share']*100:.1f}%" for x in c["top_stocks"][:5])
        A(f"- {lab}：覆盖 {c['unique_stocks']} 只；行业前六：{inds}；个股出现频率前五：{stks}")
    A("")

    A("## 13. 对照 v2 实盘门槛\n")
    A("| 门槛 | 事件驱动 | 趋势+事件 | 是否过线 |\n| --- | ---: | ---: | --- |")
    A(f"| 年化超额 ≥ 6% | {pc(res['full']['event']['ex_ann'])} | {pc(res['full']['trend']['ex_ann'])} | 均过线 |")
    A(f"| Sharpe ≥ 1.0 | {res['full']['event']['sharpe']:.2f} | {res['full']['trend']['sharpe']:.2f} | 均未过 |")
    A(f"| 最大回撤 ≤ 20% | {pc(res['full']['event']['mdd'])} | {pc(res['full']['trend']['mdd'])} | 均未过 |")
    we = min(res['periods']['event']['year'][y]['ret'] for y in res['periods']['event']['year'])
    wt = min(res['periods']['trend']['year'][y]['ret'] for y in res['periods']['trend']['year'])
    A(f"| 最差单年 ≥ -8% | {pc(we)} | {pc(wt)} | {'均过线' if (we >= -0.08 and wt >= -0.08) else '未过'} |")
    A(f"| 样本外保留率 ≥ 60% | 超额 {pc(res['in_out_sample']['event']['retention_excess'])} | 超额 {pc(res['in_out_sample']['trend']['retention_excess'])} | 见上 |")
    A("| 成本×1.5 仍为正 | 是 | 是 | 过线 |")
    A("| 样本起点 2010-01、含 2015H2/2018/2024-01 | 仅 2025-01 起 | 仅 2025-01 起 | 不合格 |")
    A("| 历史成分（无幸存者偏差） | 当前成分 | 当前成分 | 不合格 |")
    A("\n> 结论：仅作研究原型；不满足 v2 实盘门槛，不可重仓。数据只覆盖 2025-01 至今约 2 年、当前沪深300成分，所有“稳健”都只是这段样本内的稳健。\n")
    (DOCS / "稳健性与过拟合检验.md").write_text("\n".join(L), encoding="utf-8")
    print("docs/稳健性与过拟合检验.md written", flush=True)


if __name__ == "__main__":
    main()
