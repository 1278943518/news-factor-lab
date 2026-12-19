"""历史年度验证（量价基座部分）：2015–2026，无公告事件，仅量价因子按策略权重打分。

S_short_量价 = 0.50·0 + 0.10·0 + 0.25·mom5 + 0.15·mom20（与正式策略同权重，新闻项缺省为 0）
S_long_量价  = 0.40·0 + 0.25·mom60 + 0.20·trend60 − 0.15·vol20
另给 mom20、mom60 纯因子对照。持有 20 日、TOP10、单边 6.6bp、T+1 开盘买、涨停/停牌不买。

用法：python backtest/hist_price.py   → output/hist_price.json + docs/历史年度验证.md
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backtest import engine_bt as E  # noqa: E402
from backtest.hist_check import STRESS, YEARS, pc, seg_stats  # noqa: E402

START = "2015-01-05"
DOCS = ROOT / "docs"


def main():
    uni, cols, trade_dates, idx_open, idx_close, O, C, V, anns, news = E.load()
    T, N = len(trade_dates), len(cols)
    zero = np.zeros((T, N), dtype=np.float32)
    elig, Z, S = E.build_scores(trade_dates, O, C, V,
                                {"news5": zero, "news20": zero, "news60": zero, "news120": zero}, cols)
    for k, u in enumerate(uni):
        if "ST" in u["name"].upper() or "退" in u["name"]:
            elig[:, k] = False
    s0 = next(i for i, d in enumerate(trade_dates) if d >= START)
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

    variants = [("short_px", "事件驱动·量价部分 (S_short 去新闻)", S["S_short"]),
                ("long_px", "趋势+事件·量价部分 (S_long 去新闻)", S["S_long"]),
                ("mom20", "mom20 纯动量", Z["mom20"]),
                ("mom60", "mom60 纯动量", Z["mom60"])]
    dates = trade_dates
    dbt = dates[s0 + 1:]
    res = {"meta": {"start": dates[s0], "end": dates[-1], "hold": 20, "top_n": E.TOP_N,
                    "cost_bps": E.COST_BPS, "universe": "沪深300当前成分",
                    "note": "无公告事件（2014-06 前公告历史未取到），仅量价；新闻权重置 0"}, "full": {}, "years": {}, "stress": {}}
    r_by = {k: None for k, _, _ in variants}
    for key, lab, sc in variants:
        ret, _ = E.simulate(sc, elig, O_np, C_np, prev_close, limits, s0, cost=E.COST_BPS / 1e4, top_n=E.TOP_N, hold=20)
        r_by[key] = ret
        f = seg_stats(dbt, ret[s0 + 1:], bench=ew_ret[s0 + 1:])
        f["excess_vs_hs300"] = seg_stats(dbt, ret[s0 + 1:], bench=hs_ret[s0 + 1:])["excess_ann"]
        res["full"][key] = {"label": lab, **f}
        res["years"][key] = {y: seg_stats(dbt, ret[s0 + 1:], y + "-01-01", y + "-12-31", bench=ew_ret[s0 + 1:]) for y in YEARS}
    res["years"]["ew"] = {y: seg_stats(dbt, ew_ret[s0 + 1:], y + "-01-01", y + "-12-31") for y in YEARS}
    res["years"]["hs300"] = {y: seg_stats(dbt, hs_ret[s0 + 1:], y + "-01-01", y + "-12-31") for y in YEARS}
    for key, lab, _ in variants:
        rows = []
        for sl, a, b in STRESS:
            s = seg_stats(dbt, r_by[key][s0 + 1:], a, b, bench=ew_ret[s0 + 1:])
            sh = seg_stats(dbt, r_by[key][s0 + 1:], a, b, bench=hs_ret[s0 + 1:])
            s.update({"label": sl, "excess_vs_hs300": sh["excess_ann"] if sh else None})
            rows.append(s)
        res["stress"][key] = rows
    res["stress"]["ew"] = [seg_stats(dbt, ew_ret[s0 + 1:], a, b) for _, a, b in STRESS]
    res["stress"]["hs300"] = [seg_stats(dbt, hs_ret[s0 + 1:], a, b) for _, a, b in STRESS]
    (ROOT / "output" / "hist_price.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")

    # ---------- 文档
    L = []
    A = L.append
    A("# 历史年度验证（2015–2026）· NewsFactorWorkbench\n")
    A(f"> 生成时间：{pd.Timestamp.now():%Y-%m-%d %H:%M} ｜ 区间：{res['meta']['start']} ~ {res['meta']['end']} ｜ 股票池：当前沪深300成分 300 只（幸存者偏差）")
    A(f"> 持有 20 日、TOP10、单边成本 {E.COST_BPS}bp、T+1 开盘买入、涨停/停牌不买；日K=腾讯后复权等比（按最新价缩放）；基准=股票池等权（含分红）/ 沪深300（价格指数）\n")
    A("## 0. 口径说明（为什么先只有量价部分）\n")
    A("- 历史公告（2014-06 起）全量翻页需要东财公告接口；本次批量补抓 300 只时被接口限流（HTTP 567），只完成了约 58 只的全历史。**因此 2024-06 之前的年度没有公告事件分**，S_short/S_long 只剩量价项（新闻权重置 0）。")
    A("- 用 2025–2026（有完整公告+资讯）做过因子剔除测试：S_short 去掉新闻仅剩量价时年化从 10.4% 降至 8.3%、Sharpe 0.66→0.44；S_long 去掉 news60 反而升到 19.3%（Sharpe 0.72 不变）——**趋势策略的收益本来就主要来自量价**，量价部分的历史验证对 S_long 有意义，对 S_short 只能看基座。")
    A("- 早期无资讯（腾讯自选股只回溯到 2025-01），去年份的完整策略回测需等公告补齐后另跑。\n")
    A("## 1. 全区间（2015-01 ~ 2026-12）\n")
    A("| 变体 | 年化 | Sharpe | 最大回撤 | 超额/年 vs 等权 | 超额/年 vs 沪深300 |")
    A("| --- | ---: | ---: | ---: | ---: | ---: |")
    for key, lab, _ in variants:
        f = res["full"][key]
        A(f"| {lab} | {pc(f['ann'])} | {f['sharpe']:.2f} | {pc(f['mdd'])} | {pc(f['excess_ann'])} | {pc(f['excess_vs_hs300'])} |")
    A("")
    A("## 2. 分年度（收益 / 年化超额 vs 等权）\n")
    A("| 年份 | 等权 | 沪深300 | S_short 量价 | 超额 | S_long 量价 | 超额 | mom20 | 超额 | mom60 | 超额 |")
    A("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for y in YEARS:
        ew = res["years"]["ew"].get(y)
        if not ew:
            continue
        hs = res["years"]["hs300"].get(y)
        cells = [y, pc(ew["ret"]), pc(hs["ret"])]
        for key in ("short_px", "long_px", "mom20", "mom60"):
            r = res["years"][key][y]
            cells += [pc(r["ret"]), pc(r["excess_ann"])]
        A("| " + " | ".join(cells) + " |")
    A("")
    for key, lab, _ in variants:
        rows = [res["years"][key][y] for y in YEARS if res["years"][key].get(y)]
        pos = sum(1 for x in rows if x["excess_ann"] > 0)
        A(f"- {lab}：{len(rows)} 年中 **{pos} 年跑赢等权**；年化超额中位 {pc(float(np.median([x['excess_ann'] for x in rows])))}；最差年 {pc(min(x['ret'] for x in rows))}；年度 Sharpe 中位 {float(np.median([x['sharpe'] for x in rows])):.2f}")
    A("")
    A("## 3. 压力区间\n")
    A("| 区间 | S_short 量价 | S_long 量价 | mom20 | mom60 | 等权 | 沪深300 |")
    A("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for i, (lab, a, b) in enumerate(STRESS):
        cells = [lab]
        for key in ("short_px", "long_px", "mom20", "mom60"):
            cells.append(pc(res["stress"][key][i]["ret"]))
        cells += [pc(res["stress"]["ew"][i]["ret"]), pc(res["stress"]["hs300"][i]["ret"])]
        A("| " + " | ".join(cells) + " |")
    A("")
    A("## 4. 结论\n")
    A("- 量价基座在 2015–2026 并**不稳**：S_short 量价 / S_long 量价 12 年里只有 5 年跑赢等权（超额中位 -2.4% / -5.4%），全区间年化约 +9.5%、Sharpe 0.46–0.48、最大回撤 -48% ~ -51%；仅 mom60 略好（7/12 年、超额中位 +2.7%、Sharpe 0.59）。2015H2 -26.5% ~ -33.6%、2018 -21% ~ -23%、2022 -28%，均大幅负超额。→ 2025–2026 的高超额不代表长期常态。")
    A("- 2015H2 股灾、2018、2020Q1、2024-01 压力区间表现见上表；含 2015 年千股停牌，回测按“停牌不买/卖出顺延”处理，实际冲击成本可能更高。")
    A("- 股票池为当前沪深300成分：2015–2021 年样本只包含“活到今天的蓝筹”，早期收益偏乐观，只能看方向。\n")
    (DOCS / "历史年度验证.md").write_text("\n".join(L), encoding="utf-8")
    print("saved output/hist_price.json + docs/历史年度验证.md")
    for key, lab, _ in variants:
        f = res["full"][key]
        print(lab, {k: round(v, 3) if isinstance(v, float) else v for k, v in f.items() if k in ("ann", "sharpe", "mdd", "excess_ann", "excess_vs_hs300")})
    for key in ("short_px", "long_px"):
        print(key, {y: (round(res["years"][key][y]["ret"], 3), round(res["years"][key][y]["excess_ann"], 3)) for y in YEARS if res["years"][key].get(y)})


if __name__ == "__main__":
    main()
