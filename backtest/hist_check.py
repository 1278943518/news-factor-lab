"""历史年度验证：读取 output/bt_hist.json（BT_START=2015-01-05），输出分年度/压力区间统计。

用法：python backtest/hist_check.py
输出：output/hist.json + docs/历史年度验证.md
"""
import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output"
DOCS = ROOT / "docs"

YEARS = [str(y) for y in range(2015, 2027)]
STRESS = [
    ("2015H2 股灾", "2015-06-12", "2015-12-31"),
    ("2018 全年", "2018-01-01", "2018-12-31"),
    ("2020Q1 疫情", "2020-01-02", "2020-03-31"),
    ("2024-01 开年", "2024-01-01", "2024-02-29"),
    ("2024 全年", "2024-01-01", "2024-12-31"),
]


def series(nav):
    a = np.array([1.0] + list(nav), dtype=float)
    r = np.zeros(len(a))
    r[1:] = a[1:] / a[:-1] - 1.0
    return a, r[1:]


def seg_stats(dates, r, d0=None, d1=None, bench=None):
    idx = [i for i, d in enumerate(dates) if (not d0 or d >= d0) and (not d1 or d <= d1)]
    if not idx:
        return None
    x = r[idx]
    n = len(x)
    nav = float(np.prod(1 + x))
    ann = nav ** (252.0 / n) - 1.0 if n else 0.0
    sd = float(np.std(x, ddof=1)) if n > 1 else 0.0
    sh = float(np.mean(x) / sd * math.sqrt(252)) if sd > 0 else 0.0
    navs = np.cumprod(1 + x)
    mdd = float((navs / np.maximum.accumulate(navs) - 1.0).min())
    out = {"days": n, "ret": nav - 1.0, "ann": ann, "sharpe": sh, "mdd": mdd}
    if bench is not None:
        b = bench[idx]
        bn = float(np.prod(1 + b))
        out["bench_ret"] = bn - 1.0
        out["excess_ret"] = nav - bn
        out["excess_ann"] = (nav ** (252.0 / n) - 1.0) - (bn ** (252.0 / n) - 1.0)
        out["win_excess_daily"] = float(np.mean(x > b))
    return out


def pc(x, n=1):
    if x is None:
        return "—"
    return f"{x*100:+.{n}f}%"


def main():
    d = json.loads((OUT / "bt_hist.json").read_text(encoding="utf-8"))
    dates = d["nav"]["dates"]
    ser = {k: series(d["nav"][k]) for k in ("event", "trend", "ew", "hs300")}
    r = {k: v[1] for k, v in ser.items()}
    res = {"meta": d["meta"], "years": {}, "stress": {}, "full": {}}

    for k in ("event", "trend"):
        res["full"][k] = seg_stats(dates, r[k], bench=r["ew"])
        res["full"][k]["excess_vs_hs300"] = seg_stats(dates, r[k], bench=r["hs300"])["excess_ann"]
        res["full"][k]["metrics"] = {kk: vv for kk, vv in d["strategies"][k].items() if kk != "nav"}
    for k in ("event", "trend"):
        res["years"][k] = {y: seg_stats(dates, r[k], y + "-01-01", y + "-12-31", bench=r["ew"]) for y in YEARS}
    res["years"]["ew"] = {y: seg_stats(dates, r["ew"], y + "-01-01", y + "-12-31") for y in YEARS}
    res["years"]["hs300"] = {y: seg_stats(dates, r["hs300"], y + "-01-01", y + "-12-31") for y in YEARS}
    for k in ("event", "trend"):
        res["stress"][k] = []
        for lab, a, b in STRESS:
            s = seg_stats(dates, r[k], a, b, bench=r["ew"])
            sh = seg_stats(dates, r[k], a, b, bench=r["hs300"])
            s.update({"label": lab, "start": a, "end": b, "excess_vs_hs300": sh["excess_ann"] if sh else None})
            res["stress"][k].append(s)
    res["stress"]["ew"] = [seg_stats(dates, r["ew"], a, b) for _, a, b in STRESS]
    res["stress"]["hs300"] = [seg_stats(dates, r["hs300"], a, b) for _, a, b in STRESS]

    (OUT / "hist.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")

    # ---------------- 文档
    L = []
    A = L.append
    m = d["meta"]
    A("# 历史年度验证（2015–2026）· NewsFactorWorkbench\n")
    A(f"> 生成时间：{m['generated_at']} ｜ 区间：{m['period']['start']} ~ {m['period']['end']}（{m['period']['days']} 个交易日）｜ 股票池：当前沪深300成分 300 只（有幸存者偏差）")
    A(f"> 成本单边 {m['cost']['single_bps']}bp ｜ 策略：事件驱动 S_short 持有 20 日 TOP10；趋势+事件 S_long 持有 20 日 TOP10；观测起点 {m['signal_start']}")
    A("> **口径差异**：2024-12 之前的公告来自东财公告库全历史翻页（2014-06 起）；股票资讯仅 2025-01 起有覆盖，故 **2024 年及以前的 S_long 新闻 60 日只含公告、不含资讯**，早期结论主要检验公告事件 + 量价部分。日K 用腾讯后复权（按最新价缩放对齐前复权口径）。\n")
    A("## 1. 全区间（2015-01 ~ 2026-12）\n")
    A("| 策略 | 年化 | Sharpe | 最大回撤 | 超额/年 vs 等权 | 超额/年 vs 沪深300 | 日超额胜率 |")
    A("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for k, lab in (("event", "事件驱动"), ("trend", "趋势+事件")):
        f = res["full"][k]
        A(f"| {lab} | {pc(f['ann'])} | {f['sharpe']:.2f} | {pc(f['mdd'])} | {pc(f['excess_ann'])} | {pc(f['excess_vs_hs300'])} | {f['win_excess_daily']*100:.1f}% |")
    A("")
    A("## 2. 分年度收益与超额\n")
    A("| 年份 | 事件驱动 | 趋势+事件 | 等权 | 沪深300 | 事件超额(等权) | 趋势超额(等权) | 事件Sharpe | 趋势Sharpe | 事件回撤 | 趋势回撤 |")
    A("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for y in YEARS:
        e = res["years"]["event"].get(y)
        t = res["years"]["trend"].get(y)
        ew = res["years"]["ew"].get(y)
        hs = res["years"]["hs300"].get(y)
        if not e or not t:
            A(f"| {y} | — | — | — | — | — | — | — | — | — | — |")
            continue
        A(f"| {y} | {pc(e['ret'])} | {pc(t['ret'])} | {pc(ew['ret'])} | {pc(hs['ret'])} | {pc(e['excess_ann'])} | {pc(t['excess_ann'])} | {e['sharpe']:.2f} | {t['sharpe']:.2f} | {pc(e['mdd'])} | {pc(t['mdd'])} |")
    A("")
    ys = [y for y in YEARS if res["years"]["event"].get(y)]
    for lab, k in (("事件驱动", "event"), ("趋势+事件", "trend")):
        rows = [res["years"][k][y] for y in ys]
        pos = sum(1 for x in rows if x["excess_ann"] > 0)
        A(f"- {lab}：{len(rows)} 个年度中 **{pos} 年跑赢等权**；年化超额中位 {pc(float(np.median([x['excess_ann'] for x in rows])))}；最差年 {pc(min(x['ret'] for x in rows))}；最好年 {pc(max(x['ret'] for x in rows))}；年度 Sharpe 中位 {float(np.median([x['sharpe'] for x in rows])):.2f}")
    A("")
    A("## 3. 压力区间（v2 要求 2015H2 / 2018 / 2024-01）\n")
    A("| 区间 | 事件驱动 | 趋势+事件 | 等权 | 沪深300 | 事件超额(vs 沪深300) | 趋势超额(vs 沪深300) | 事件回撤 | 趋势回撤 |")
    A("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for i, (lab, a, b) in enumerate(STRESS):
        e = res["stress"]["event"][i]
        t = res["stress"]["trend"][i]
        ew = res["stress"]["ew"][i]
        hs = res["stress"]["hs300"][i]
        A(f"| {lab} | {pc(e['ret'])} | {pc(t['ret'])} | {pc(ew['ret'])} | {pc(hs['ret'])} | {pc(e['excess_vs_hs300'])} | {pc(t['excess_vs_hs300'])} | {pc(e['mdd'])} | {pc(t['mdd'])} |")
    A("")
    A("## 4. 结论与保留\n")
    f_e, f_t = res["full"]["event"], res["full"]["trend"]
    A(f"- 全区间：事件驱动年化 {pc(f_e['ann'])}（Sharpe {f_e['sharpe']:.2f}，回撤 {pc(f_e['mdd'])}，超额 vs 等权 {pc(f_e['excess_ann'])}/年）；趋势+事件 {pc(f_t['ann'])}（Sharpe {f_t['sharpe']:.2f}，回撤 {pc(f_t['mdd'])}，超额 {pc(f_t['excess_ann'])}/年）")
    A("- 股票池是**当前**沪深300成分，2015 年的样本里只包含“活到今天的大盘蓝筹” → 早期收益与超额偏乐观，尤其 2015–2021 年；这组验证只能看“方向是否一致”，不能当无偏估计。")
    A("- 2024 年及以前没有资讯数据，S_long 的 news60 只含公告事件；因此早期是对“公告事件 + 量价”的验证，不是对完整口径的验证。")
    A("- 2015 年全年含股灾、千股停牌，回测按停牌不买/顺延卖出处理，仍无法完全还原流动性与跌停卖不出的损失。\n")
    (DOCS / "历史年度验证.md").write_text("\n".join(L), encoding="utf-8")
    print("saved output/hist.json & docs/历史年度验证.md")
    for k in ("event", "trend"):
        print(k, "full", {kk: round(vv, 4) if isinstance(vv, float) else vv for kk, vv in res["full"][k].items() if kk != "metrics"})
    print("yearly(event):", {y: (round(res["years"]["event"][y]["ret"], 3), round(res["years"]["event"][y]["excess_ann"], 3)) for y in ys})
    print("yearly(trend):", {y: (round(res["years"]["trend"][y]["ret"], 3), round(res["years"]["trend"][y]["excess_ann"], 3)) for y in ys})


if __name__ == "__main__":
    main()
