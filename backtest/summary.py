"""从 output/backtest.json 生成可读摘要：docs/策略与回测说明.md + 控制台速览。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BT = ROOT / "output" / "backtest.json"
DOC = ROOT / "docs" / "策略与回测说明.md"


def pc(v, d=1, sign=True):
    if v is None:
        return "—"
    return (f"{v*100:+.{d}f}%" if sign else f"{v*100:.{d}f}%")


def main():
    bt = json.loads(BT.read_text(encoding="utf-8"))
    meta, st, grid, ic, es, ls, nav, mon = (bt["meta"], bt["strategies"], bt["horizon_study"], bt["ic"],
                                            bt["event_study"], bt["long_short"], bt["nav"], bt["monthly"])
    L = []
    A = L.append
    A("# 新闻因子工作台 · 2025 回测、买卖时机与策略说明")
    A("")
    A(f"> 生成时间：{meta['generated_at']} ｜ 区间：{meta['period']['start']} ~ {meta['period']['end']}（{meta['period']['days']} 个交易日）")
    A("> 研究口径，不构成投资建议。")
    A("")
    A("## 一、回测口径（先看口径再看数字）")
    A("")
    A(f"- **股票池**：{meta['universe']['name']} {meta['universe']['n']} 只（{meta['universe']['note']}）。")
    A(f"- **数据**：日K {meta['data']['bars']}；事件来自{meta['data']['events']}（公告 {meta['data']['ann_count']:,} 条 → 合并事件 {meta['data']['event_merged']:,} 个）。")
    A(f"- **新闻历史**：{meta['data']['news_history']}。")
    A(f"- **交易口径**：{meta['execution']}。")
    A(f"- **成本**：{meta['cost']['desc']}（单边 {meta['cost']['single_bps']:.0f}bp，双边 {meta['cost']['round_trip_bps']:.0f}bp）。")
    A(f"- **评分**：短线 = {meta['scores']['S_short']}；中长线 = {meta['scores']['S_long']}；{meta['scores']['z']}。")
    A("")
    A("### 偏差与局限（必读）")
    A("")
    for b in meta["biases"]:
        A(f"- {b}")
    A("")
    A("## 二、策略绩效")
    A("")
    A("| 策略 | 持有 | 年化 | 累计 | 等权基准年化 | 超额/年(vs等权) | 超额/年(vs沪深300) | 波动 | Sharpe | 最大回撤 | IR | 日超额胜率 | 年换手(单边) |")
    A("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for label, m in [("事件驱动·持有20日", st["event"]), ("趋势+事件·持有10日", st["trend"]),
                     ("事件驱动 @12bp", st["event_12bp"]), ("趋势+事件 @12bp", st["trend_12bp"])]:
        A(f"| {label} | {m['hold']}日 | {pc(m['annual'])} | {pc(m['total'])} | {pc(m['bench_annual'])} | {pc(m['excess_annual'])} | "
          f"{pc(m.get('excess_annual_vs_hs300'))} | {pc(m['vol'],1,False)} | {m['sharpe']:.2f} | {pc(m['mdd'])} | "
          f"{m['excess_sharpe_ir']:.2f} | {pc(m['daily_win_excess'],1,False)} | {m.get('turnover_annual_1side',0):.0f}× |")
    A("")
    if bt.get("yearly"):
        A("")
        A("### 分年度收益（%）")
        A("")
        A("| 年份 | 事件驱动 | 趋势+事件 | 等权 | 沪深300 |")
        A("| --- | ---: | ---: | ---: | ---: |")
        for y in sorted(bt["yearly"]["event"]):
            A(f"| {y} | " + " | ".join(f"{bt['yearly'][k][y]*100:+.2f}" for k in ["event", "trend", "ew", "hs300"]) + " |")
    A("")
    A("### 净值曲线（月末采样，起算 1.00）")
    A("")
    A("| 日期 | 事件驱动 | 趋势+事件 | 等权 | 沪深300 |")
    A("| --- | ---: | ---: | ---: | ---: |")
    dates = nav["dates"]
    picks = [i for i in range(len(dates)) if i == 0 or i == len(dates) - 1 or dates[i][:7] != dates[i - 1][:7]]
    for i in picks:
        A(f"| {dates[i]} | {nav['event'][i]:.3f} | {nav['trend'][i]:.3f} | {nav['ew'][i]:.3f} | {nav['hs300'][i]:.3f} |")
    A("")
    A("### 月度收益（%）")
    A("")
    A("| 月份 | 事件驱动 | 趋势+事件 | 等权 | 沪深300 |")
    A("| --- | ---: | ---: | ---: | ---: |")
    for mk in sorted(mon["event"]):
        row = [mon[k].get(mk) for k in ["event", "trend", "ew", "hs300"]]
        A("| " + mk + " | " + " | ".join("—" if v is None else f"{v:+.2f}" for v in row) + " |")
    A("")
    A("## 三、新闻多久后有效：论文依据与 A 股实证")
    A("")
    A("### 3.1 原论文（Factor Zoo Meets the News Library, 2026-11）")
    A("")
    A("- 评估窗口：新闻后 1/2/5/10/20/40/60/90/120 个交易日（Figure 15）；单因子统一用 60 个交易日（5.3 节）。")
    A("- 盈余新闻：随后 120 个交易日续涨 9.3%（占初始+后续总反应 8.5%）；业绩指引 7.7%、分析师新闻 7.8%、信贷融资 6.6%、股权融资与分红 7.5%。")
    A("- 228 个新闻因子中 39.5% 延续显著为正、5.7% 显著为负；中位因子新闻日后 60 日仍兑现 3.7% 后续反应。")
    A("- 负面语气只在 1–2 日有延续（1 日 t=1.69 → 2 日 0.62 → 5 日 0.22），很快消失。")
    A("- 组合做法：月度调仓、新闻信号取过去 6 个月平均（换手 68%→17%/月，扣费后更优）、市值行业中性化、每 1 美元换手扣 10bp。")
    A("")
    A("### 3.2 A 股公告事件后的累计超额（相对沪深300，生效日收盘起算，%）")
    A("")
    hs = [0, 1, 2, 3, 5, 10, 15, 20, 30, 40, 60]
    A("| 事件组 | 样本 | " + " | ".join(f"{h}日" for h in hs) + " |")
    A("| --- | ---: | " + " | ".join("---:" for _ in hs) + " |")
    for label, g in [("利好", es.get("pos")), ("利空", es.get("neg"))]:
        if not g:
            continue
        A(f"| {label} | {g['n']} | " + " | ".join(f"{g[str(h)]['mean']:+.2f} ({g[str(h)]['hit']*100:.0f}%)" for h in hs) + " |")
    A("")
    A("括号内为累计超额为正的事件占比（胜率）。")
    A("")
    A("### 3.3 分事件类型（样本 ≥ 20，%）")
    A("")
    A("| 类型 | 方向 | 样本 | 1日 | 5日 | 10日 | 20日 | 40日 | 60日 | 20日胜率 | 60日t |")
    A("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for t in es.get("types", []):
        A(f"| {t['label']} | {'利好' if t['polarity']>0 else '利空'} | {t['n']} | " +
          " | ".join(f"{t[str(h)]['mean']:+.2f}" for h in [1, 5, 10, 20, 40, 60]) +
          f" | {t['20']['hit']*100:.0f}% | {t['60']['t']:.1f} |")
    A("")
    A("### 3.4 持有期网格（Top10 多头，扣单边8bp；高亮=该因子 Sharpe 最优）")
    A("")
    A("| 因子 | 持有 | 年化 | 超额/年 vs 等权 | Sharpe | 最大回撤 | IR | 日超额胜率 | 年换手 |")
    A("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    names = {"S_short": "短线合成分", "S_long": "中长线合成分", "news5": "纯新闻5日", "news20": "纯新闻20日",
             "news60": "纯新闻60日", "mom20": "20日动量", "mom60": "60日动量"}
    for k, label in names.items():
        rows = grid.get(k) or []
        if not rows:
            continue
        best = max(rows, key=lambda r: r["sharpe"])["hold"]
        for r in rows:
            mark = "**" if r["hold"] == best else ""
            A(f"| {label} | {mark}{r['hold']}日{mark} | {pc(r['annual'])} | {pc(r['excess_annual'])} | {r['sharpe']:.2f} | "
              f"{pc(r['mdd'])} | {r['excess_sharpe_ir']:.2f} | {pc(r['daily_win_excess'],1,False)} | {r['turnover_annual_1side']:.0f}× |")
    A("")
    A("### 3.5 Rank IC（逐日横截面 Spearman）")
    A("")
    A("| 因子 | 1日 | 3日 | 5日 | 10日 | 20日 |")
    A("| --- | ---: | ---: | ---: | ---: | ---: |")
    for k in ["news5", "news20", "news60", "mom20", "mom60", "S_short", "S_long"]:
        cells = []
        for h in [1, 3, 5, 10, 20]:
            d = ic[k][str(h)]
            cells.append(f"{d['ic']:+.3f} (t={d['t']:.1f})")
        A(f"| {k} | " + " | ".join(cells) + " |")
    A("")
    A("### 3.6 多空因子诊断（前 10% 减后 10%，持有 20 日，扣费）")
    A("")
    A("| 因子 | 年化 | Sharpe | 最大回撤 | IC(20日) |")
    A("| --- | ---: | ---: | ---: | ---: |")
    for r in ls:
        A(f"| {r['factor']} | {pc(r['long'])} | {r['sharpe']:.2f} | {pc(r['mdd'])} | {r['ic20']:+.3f} |")
    A("")
    A("## 四、落地策略规则卡")
    A("")
    A("**策略 A · 事件驱动（S_short 打分 · 持有 20 日）**")
    A("")
    A("事件驱动：每个交易日收盘后按 0.50·新闻5日 + 0.10·新闻20日 + 0.25·5日动量 + 0.15·20日动量 取前 10 名等权。")
    A("2. 买入：次日（T+1）开盘买入；开盘涨停（主板≥9.8%、双创≥19.8%）或停牌则放弃该票，不追高不顺延。")
    A("卖出：买入后第 20 个交易日收盘卖出；卖出日停牌顺延到复牌收盘。")
    A("仓位：资金分 20 份，每天新开 1 份滚动持有；单批次单票 10%，滚动满仓时单票约 0.5% 总仓。")
    A("5. 成本：买卖各单边 8bp 计入；12bp 压力测试见第二节。")
    A("")
    A("**策略 B · 趋势+事件（S_long 打分 · 持有 10 日）**")
    A("")
    A("1. 选股：按 0.40·新闻60日 + 0.25·60日动量 + 0.20·60日趋势 − 0.15·20日波动 取前 10 名等权；与策略 A 前 10 重叠者为双维度交集。")
    A("2. 买入/卖出/仓位/成本同策略 A，持有期改为 10 个交易日（趋势+事件打分在 3–20 日有效，10 日 Sharpe 最高）。")
    A("")
    A("**未回测、不建议直接加上（需另行验证）**：固定止损、利空提前离场、大盘择时、跌停卖出受限。")
    A("")
    A("## 四点五、对照实盘验收线（v2）")
    A("")
    A("门槛：年化超额 ≥6%、Sharpe ≥1.0、最大回撤 ≤20%、成本×1.5 仍为正（须同时满足）。")
    A("")
    A("| 策略 | 超额/年 | Sharpe | 最大回撤 | 成本×1.5后年化 | 是否过线 |")
    A("| --- | ---: | ---: | ---: | ---: | --- |")
    for label, m, m12 in [("事件驱动·20日", st["event"], st["event_12bp"]), ("趋势+事件·10日", st["trend"], st["trend_12bp"])]:
        ok = (m["excess_annual"] >= 0.06 and m["sharpe"] >= 1.0 and m["mdd"] >= -0.20 and m12["annual"] > 0)
        A(f"| {label} | {pc(m['excess_annual'])} | {m['sharpe']:.2f} | {pc(m['mdd'])} | {pc(m12['annual'])} | {'过线' if ok else '未过线'} |")
    A("")
    A("结论：两条策略都**未过线**，只能作为研究原型/小仓位试验，不能重仓实盘。")
    A("")
    A("## 五、待你决定 / 已知缺口")
    A("")
    A("1. 成本参数：当前单边 8bp（含佣金万2.5、过户费、滑点、卖出印花税）。若你的实际佣金/滑点不同，改 `backtest/engine_bt.py` 的 `COST_BPS` 重跑。")
    A("2. 历史新闻：已用腾讯自选股个股资讯回补 2025-01 至今（标题级规则抽取，无正文语义）；2025 之前的新闻仍缺，要更早样本需付费源。")
    A("3. 幸存者偏差：只有当前沪深300成分与现存个股；要消除需历史成分与退市股数据（付费）。")
    A("4. 语义抽取：当前为标题规则词典；如同意，可接 DeepSeek 对标题做语义分类（有 key，会产生调用费用与耗时）。")
    A("5. 访问方式：页面目前是本地单文件（output/dashboard.html），每日 18:30 云端定时任务更新并推送飞书；是否需要额外发布成公网链接（每天重新发布一次）？")
    A("")
    DOC.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("written", DOC)

    # 控制台速览
    print("\n== 策略 ==")
    for label, m in [("事件驱动20日", st["event"]), ("趋势+事件10日", st["trend"]), ("事件驱动12bp", st["event_12bp"]), ("趋势+事件12bp", st["trend_12bp"])]:
        print(f"{label}: 年化 {pc(m['annual'])} 累计 {pc(m['total'])} 超额(vsEW) {pc(m['excess_annual'])} "
              f"Sharpe {m['sharpe']:.2f} MDD {pc(m['mdd'])} IR {m['excess_sharpe_ir']:.2f} 日胜率 {pc(m['daily_win_excess'],1,False)}")
    print("\n== 持有期网格 Sharpe ==")
    for k, rows in grid.items():
        print(k, " ".join(f"{r['hold']}d:{r['sharpe']:.2f}({pc(r['annual'])})" for r in rows))
    print("\n== IC ==")
    for k, d in ic.items():
        print(k, " ".join(f"{h}d:{v['ic']:+.3f}(t{v['t']:.1f})" for h, v in d.items()))
    print("\n== 事件CAR ==")
    for label, g in [("利好", es.get("pos")), ("利空", es.get("neg"))]:
        if g:
            print(label, "n=", g["n"], " ".join(f"{h}d:{g[str(h)]['mean']:+.2f}%" for h in [0, 1, 2, 3, 5, 10, 20, 40, 60]))
    print("\n== 多空 ==")
    for r in ls:
        print(r["factor"], f"年化 {pc(r['long'])} Sharpe {r['sharpe']:.2f} MDD {pc(r['mdd'])}")


if __name__ == "__main__":
    main()
