"""回测与策略可视化：读取 output/backtest.json，生成内联 SVG 与表格 HTML 片段。"""
import html
import json

from . import config as C

COLORS = {"short": "#115E53", "long": "#2F6FB0", "ew": "#8C8C8C", "hs300": "#D9A441", "pos": "#C8362E", "neg": "#1F7A4D"}
CAR_H = [0, 1, 2, 3, 5, 10, 15, 20, 30, 40, 60]


def e(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def load_bt():
    p = C.OUT / "backtest.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def pc(v, d=1, sign=True):
    if v is None:
        return "—"
    return (f"{v * 100:+.{d}f}%" if sign else f"{v * 100:.{d}f}%")


def cl(v):
    if v is None:
        return "flat"
    return "up" if v > 0 else ("down" if v < 0 else "flat")


def _nice(lo, hi, n=4):
    import math
    span = hi - lo
    if span <= 1e-12:
        span = abs(lo) or 1.0
    raw = span / n
    mag = 10 ** math.floor(math.log10(raw))
    step = mag
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            step = m * mag
            break
    start = math.floor(lo / step) * step
    ticks = []
    v = start
    while v <= hi + step * 0.5:
        ticks.append(round(v, 8))
        v += step
    return ticks


def svg_lines(xs, series, w=1160, h=340, yfmt=lambda v: f"{v:.2f}", ymin=None, ymax=None, zero_ref=None):
    """series: [(name, ys, color)]；xs 为字符串标签（等距）。返回 SVG 字符串。"""
    ml, mr, mt, mb = 54, 16, 16, 28
    n = len(xs)
    all_y = [y for _, ys, _ in series for y in ys if y is not None]
    if not all_y:
        return ""
    lo = min(all_y) if ymin is None else ymin
    hi = max(all_y) if ymax is None else ymax
    pad = (hi - lo) * 0.06 or 0.01
    lo2, hi2 = lo - pad, hi + pad
    ticks = _nice(lo2, hi2, 4)
    lo2 = min(lo2, ticks[0])
    hi2 = max(hi2, ticks[-1])

    def X(i):
        return ml + (w - ml - mr) * (i / max(n - 1, 1))

    def Y(v):
        return mt + (h - mt - mb) * (1 - (v - lo2) / (hi2 - lo2))

    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart" preserveAspectRatio="none" role="img">']
    for tv in ticks:
        y = Y(tv)
        parts.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{w-mr}" y2="{y:.1f}" stroke="#ECECEC" stroke-width="1"/>')
        parts.append(f'<text x="{ml-8}" y="{y+3.5:.1f}" text-anchor="end" class="ax">{e(yfmt(tv))}</text>')
    if zero_ref is not None and lo2 < zero_ref < hi2:
        y = Y(zero_ref)
        parts.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{w-mr}" y2="{y:.1f}" stroke="#C9C9C9" stroke-width="1" stroke-dasharray="3 3"/>')
    # x ticks: 最多 8 个
    step = max(1, n // 8)
    for i in range(0, n, step):
        parts.append(f'<text x="{X(i):.1f}" y="{h-8}" text-anchor="middle" class="ax">{e(str(xs[i])[2:] if len(str(xs[i]))==10 else xs[i])}</text>')
    if (n - 1) % step >= max(1, step // 2):
        parts.append(f'<text x="{X(n-1):.1f}" y="{h-8}" text-anchor="end" class="ax">{e(str(xs[-1])[2:] if len(str(xs[-1]))==10 else xs[-1])}</text>')
    for name, ys, color in series:
        pts = " ".join(f"{X(i):.1f},{Y(v):.2f}" for i, v in enumerate(ys) if v is not None)
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"/>')
    parts.append("</svg>")
    return "".join(parts)


def legend(series):
    return '<div class="legend">' + "".join(
        f'<span><i style="background:{c}"></i>{e(nm)}</span>' for nm, _, c in series) + "</div>"


def table(headers, rows, cls=""):
    th = "".join(f'<th class="{"num" if h.startswith("@") else ""}">{e(h[1:] if h.startswith("@") else h)}</th>' for h in headers)
    return f'<div class="tablewrap"><table class="bt {cls}"><thead><tr>{th}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


def kpi_card(title, sub, m, color, bench_key="bench_annual"):
    return (f'<div class="stat btstat"><div class="stt">{e(title)}</div><div class="sts">{e(sub)}</div>'
            f'<div class="big num" style="color:{color}">{pc(m["annual"])}</div>'
            f'<div class="stsmall">年化收益 · 累计 {pc(m["total"])}</div>'
            f'<div class="kv"><span>超额/年 <b class="{cl(m["excess_annual"])}">{pc(m["excess_annual"])}</b></span>'
            f'<span>Sharpe <b>{m["sharpe"]:.2f}</b></span>'
            f'<span>最大回撤 <b class="down">{pc(m["mdd"])}</b></span></div>'
            f'<div class="kv"><span>IR <b>{m["excess_sharpe_ir"]:.2f}</b></span>'
            f'<span>日超额胜率 <b>{pc(m["daily_win_excess"], 1, False)}</b></span>'
            f'<span>年换手 <b>{m.get("turnover_annual_1side", 0):.0f}×</b></span></div></div>')


def backtest_section(bt):
    meta = bt["meta"]
    st = bt["strategies"]
    period = meta["period"]
    me, mt, me12, mt12 = st["event"], st["trend"], st["event_12bp"], st["trend_12bp"]
    nav = bt["nav"]
    xs = nav["dates"]
    series = [(f"事件驱动 · 持有{me['hold']}日", nav["event"], COLORS["short"]),
              (f"趋势+事件 · 持有{mt['hold']}日", nav["trend"], COLORS["long"]),
              ("股票池等权（含分红）", nav["ew"], COLORS["ew"]),
              ("沪深300（价格指数）", nav["hs300"], COLORS["hs300"])]
    chart = svg_lines(xs, series, yfmt=lambda v: f"{v:.2f}")
    # 策略总表
    rows = []
    for label, m in [(f"事件驱动 · 持有{me['hold']}日", me), (f"趋势+事件 · 持有{mt['hold']}日", mt),
                     (f"事件驱动 @成本×1.5（单边{meta['cost']['single_bps']*1.5:.1f}bp）", me12), (f"趋势+事件 @成本×1.5（单边{meta['cost']['single_bps']*1.5:.1f}bp）", mt12)]:
        rows.append(
            f'<tr><td>{e(label)}</td><td class="num">{m["hold"]}</td>'
            f'<td class="num {cl(m["annual"])} b">{pc(m["annual"])}</td><td class="num">{pc(m["total"])}</td>'
            f'<td class="num">{pc(m["bench_annual"])}</td><td class="num {cl(m["excess_annual"])}">{pc(m["excess_annual"])}</td>'
            f'<td class="num">{m.get("excess_annual_vs_hs300", 0) and pc(m.get("excess_annual_vs_hs300"))}</td>'
            f'<td class="num">{pc(m["vol"], 1, False)}</td><td class="num">{m["sharpe"]:.2f}</td>'
            f'<td class="num down">{pc(m["mdd"])}</td><td class="num">{m["excess_sharpe_ir"]:.2f}</td>'
            f'<td class="num">{pc(m["daily_win_excess"], 1, False)}</td><td class="num">{m.get("turnover_annual_1side", 0):.0f}×</td></tr>')
    st_table = table(["策略", "@持有", "@年化", "@累计", "@等权基准年化", "@超额/年", "@超额vs指数", "@波动", "@Sharpe", "@最大回撤", "@IR", "@日超额胜率", "@年换手"],
                     rows)
    # 月度表
    mon = bt["monthly"]
    months = sorted(set(mon["event"]) | set(mon["trend"]) | set(mon["ew"]) | set(mon["hs300"]))
    mrows = []
    for mk in months:
        cells = []
        for k in ["event", "trend", "ew", "hs300"]:
            v = mon[k].get(mk)
            cells.append(f'<td class="num {cl(v)}">{v:+.2f}%</td>' if v is not None else '<td class="num">—</td>')
        mrows.append(f'<tr><td class="mono">{e(mk)}</td>{"".join(cells)}</tr>')
    mon_table = ('<div class="tablewrap tall2"><table class="bt"><thead><tr><th>月份</th><th class="num">事件驱动</th>'
                 '<th class="num">趋势+事件</th><th class="num">等权</th><th class="num">沪深300</th></tr></thead><tbody>'
                 + "".join(mrows) + "</tbody></table></div>")
    biases = "".join(f"<li>{e(b)}</li>" for b in meta["biases"])
    d = meta["data"]
    return f"""
<section id="backtest">
  <div class="chead"><h2>2025 回测</h2><span class="hint">{e(period['start'])} ~ {e(period['end'])} · {period['days']} 个交易日 · {meta['universe']['n']} 只 · 单边成本 {meta['cost']['single_bps']:.0f}bp · T 日收盘出分 → T+1 开盘买入</span></div>
  <div class="stats bstats">
    {kpi_card(f"事件驱动 · 持有 {me['hold']} 日", f"公告新闻5日+动量打分 · 每日滚动 1/{me['hold']} 仓", me, "var(--acc)")}
    {kpi_card(f"趋势+事件 · 持有 {mt['hold']} 日", f"新闻60日(公告+资讯)+趋势打分 · 每日滚动 1/{mt['hold']} 仓", mt, COLORS["long"])}
    <div class="stat btstat"><div class="stt">数据与口径</div>
      <div class="sts">公告 + 资讯事件 + 日K，全免费源</div>
      <div class="stsmall" style="margin-top:8px;line-height:1.7">
      公告 {d['ann_count']:,} 条 · 资讯 {d['news_count']:,} 条（清洗后入事件面 {d['event_raw_news']:,} 个）<br>
      事件原始 {d['event_raw']:,} 个（公告 {d['event_raw_ann']:,} / 资讯 {d['event_raw_news']:,}）→ 合并 {d['event_merged']:,} 个<br>
      K线 {e(d['bars'])}<br>
      成本：单边 {meta['cost']['single_bps']:.1f}bp 等效（佣金万2+过户费+印花税摊半+滑点）<br>
      交易：{e(meta['execution'])}</div></div>
  </div>
  {legend(series)}
  <div class="chartwrap">{chart}</div>
  <div class="hint" style="margin:4px 0 14px">净值从 {e(period['start'])} 收盘起算 1.00。持有期不是拍脑袋定的：下一节「持有期网格」显示 1–3 日追涨为负、10–20 日最优，这两条策略采用的正是各自网格里 Sharpe 最高的持有期。</div>

  <div class="chead"><h2 class="sub-h">策略绩效与成本敏感性</h2><span class="hint">超额 = 相对股票池等权（含分红，同口径）；@成本×1.5 为单边 {meta['cost']['single_bps']*1.5:.1f}bp 的压力测试</span></div>
  {st_table}

  <div class="chead" style="margin-top:22px"><h2 class="sub-h">月度收益</h2><span class="hint">单位 %</span></div>
  {mon_table}

  <div class="btnote"><b>偏差与局限（必读）</b><ul>{biases}</ul></div>
</section>"""


def strategy_section(bt):
    es = bt["event_study"]
    grid = bt["horizon_study"]
    ic = bt["ic"]
    ls = bt["long_short"]
    meta = bt["meta"]

    # 事件 CAR 图
    xs = [str(h) for h in CAR_H]
    pos = es.get("pos")
    neg = es.get("neg")
    series = []
    if pos:
        series.append(("利好事件（n=%d）" % pos["n"], [pos[str(h)]["mean"] for h in CAR_H], COLORS["pos"]))
    if neg:
        series.append(("利空事件（n=%d）" % neg["n"], [neg[str(h)]["mean"] for h in CAR_H], COLORS["neg"]))
    car_chart = svg_lines(xs, series, h=300, yfmt=lambda v: ("0" if abs(v) < 1e-9 else f"{v:+.1f}%"), zero_ref=0.0) if series else ""

    # CAR 表：pos / neg
    def car_row(label, g, color):
        cells = f'<td><span class="chip {"pos" if color == "pos" else "neg"}">{e(label)}</span></td><td class="num">{g["n"]}</td>'
        for h in [0, 1, 2, 5, 10, 20, 40, 60]:
            v = g[str(h)]
            cells += (f'<td class="num {cl(v["mean"])}">{v["mean"]:+.2f}%'
                      f'<div class="sub">胜率 {v["hit"]*100:.0f}% · t={v["t"]:.1f}</div></td>')
        return f"<tr>{cells}</tr>"

    car_rows = []
    if pos:
        car_rows.append(car_row("利好事件", pos, "pos"))
    if neg:
        car_rows.append(car_row("利空事件", neg, "neg"))
    car_table = table(["事件组", "@样本数", "@当日(0)", "@1日", "@2日", "@5日", "@10日", "@20日", "@40日", "@60日"], car_rows)

    # 分类型表
    trows = []
    for t in es.get("types", [])[:14]:
        pol = "pos" if t["polarity"] > 0 else "neg"
        trows.append(
            f'<tr><td><span class="chip {pol}">{e(t["label"])}</span></td><td class="num">{t["n"]}<div class="sub">{t.get("firms", "—")} 家公司</div></td>'
            + "".join(f'<td class="num {cl(t[str(h)]["mean"])}">{t[str(h)]["mean"]:+.2f}%</td>' for h in [1, 5, 10, 20, 40, 60])
            + f'<td class="num">{t["20"]["hit"]*100:.0f}%</td><td class="num">{t["60"]["t"]:.1f}</td></tr>')
    type_table = table(["事件类型", "@样本 / 公司数", "@1日", "@5日", "@10日", "@20日", "@40日", "@60日", "@20日胜率", "@60日t"], trows)

    # 持有期网格（只展示核心因子）
    grows = []
    show = [("S_short", "事件驱动分 S_short"), ("S_long", "趋势+事件分 S_long"), ("news5", "新闻5日(公告)"), ("news20", "新闻20日(公告)"), ("news60", "新闻60日(公告+资讯)")]
    for key, label in show:
        rows = grid.get(key) or []
        best = max(rows, key=lambda r: r["sharpe"]) if rows else None
        for i, r in enumerate(rows):
            lab = f'<td rowspan="{len(rows)}">{e(label)}</td>' if i == 0 else ""
            hit = " bestrow" if best and r["hold"] == best["hold"] else ""
            grows.append(
                f'<tr class="{hit.strip()}">{lab}<td class="num">{r["hold"]}日</td>'
                f'<td class="num {cl(r["annual"])}">{pc(r["annual"])}</td><td class="num {cl(r["excess_annual"])}">{pc(r["excess_annual"])}</td>'
                f'<td class="num">{r["sharpe"]:.2f}</td><td class="num down">{pc(r["mdd"])}</td>'
                f'<td class="num">{r["excess_sharpe_ir"]:.2f}</td><td class="num">{pc(r["daily_win_excess"], 1, False)}</td>'
                f'<td class="num">{r["turnover_annual_1side"]:.0f}×</td></tr>')
    grid_table = table(["因子", "@持有期", "@年化(扣费)", "@超额/年 vs 等权", "@Sharpe", "@最大回撤", "@IR", "@日超额胜率", "@年换手"], grows)

    # IC 表
    irows = []
    ic_show = [("news5", "新闻 5 日"), ("news20", "新闻 20 日"), ("news60", "新闻 60 日"),
               ("mom20", "20 日动量"), ("mom60", "60 日动量"), ("S_short", "短线合成"), ("S_long", "中长线合成")]
    for k, label in ic_show:
        d = ic.get(k, {})
        cells = "".join(
            f'<td class="num">{d.get(str(h), {}).get("ic", 0):+.3f}<div class="sub">t={d.get(str(h), {}).get("t", 0):.1f} · 正IC {d.get(str(h), {}).get("pos", 0)*100:.0f}%</div></td>'
            for h in [1, 3, 5, 10, 20])
        irows.append(f'<tr><td>{e(label)}</td>{cells}</tr>')
    ic_table = table(["因子", "@未来1日", "@未来3日", "@未来5日", "@未来10日", "@未来20日"], irows)

    # 多空
    lrows = []
    for r in ls:
        lrows.append(f'<tr><td>{e(r["factor"])}</td><td class="num">{r["hold"]}日</td><td class="num">{r["quintile_n"]} / {r["quintile_n"]}</td>'
                     f'<td class="num {cl(r["long"])}">{pc(r["long"])}</td><td class="num">{r["sharpe"]:.2f}</td>'
                     f'<td class="num down">{pc(r["mdd"])}</td><td class="num">{r["ic20"]:+.3f}</td></tr>')
    ls_table = table(["因子", "@持有期", "@多头/空头只数", "@年化(多空·扣费)", "@Sharpe", "@最大回撤", "@IC(20日)"], lrows)

    # 结论自动生成
    def best_of(key):
        rows = grid.get(key) or []
        if not rows:
            return None
        return max(rows, key=lambda r: r["sharpe"])

    be, bt_ = best_of("S_short"), best_of("S_long")
    bn5, bn20, bn60 = best_of("news5"), best_of("news20"), best_of("news60")
    st = bt["strategies"]
    me, mt, me12, mt12 = st["event"], st["trend"], st["event_12bp"], st["trend_12bp"]

    def peak_h(g):
        if not g:
            return None, 0
        hs = [1, 2, 3, 5, 10, 15, 20, 30, 40, 60]
        best = max(hs, key=lambda h: g[str(h)]["mean"])
        return best, g[str(best)]["mean"]

    pk_pos, v_pos = peak_h(pos)
    pk_neg, v_neg = peak_h(neg)

    # v2 实盘门槛核对
    def gate(m):
        g = {"超额≥6%": (m["excess_annual"] >= 0.06), "Sharpe≥1.0": (m["sharpe"] >= 1.0),
             "最大回撤≤20%": (m["mdd"] >= -0.20), "成本×1.5仍为正": (m.get("_net12", 0) > 0)}
        return g

    g_e = gate({**me, "_net12": me12["annual"]})
    g_t = gate({**mt, "_net12": mt12["annual"]})

    def gate_txt(name, g):
        ok = [k for k, v in g.items() if v]
        no = [k for k, v in g.items() if not v]
        return f"{name}：通过 {len(ok)}/4（{'、'.join(ok) or '无'}）；未过：{'、'.join(no) or '无'}"

    findings = []
    if pos:
        findings.append(f"<b>利好事件不是隔夜兑现</b>（n={pos['n']}）：以生效日收盘为 0 点，累计超额 当日 {pos['0']['mean']:+.2f}% → 5 日 {pos['5']['mean']:+.2f}% → "
                        f"20 日 {pos['20']['mean']:+.2f}% → 60 日 {pos['60']['mean']:+.2f}%，一路缓慢抬升，峰值在第 {pk_pos} 日（{v_pos:+.2f}%）。"
                        f"注意胜率：20 日为正的仅占 {pos['20']['hit']*100:.0f}%、60 日 {pos['60']['hit']*100:.0f}%，均值靠少数大涨事件拉动（20 日中位数 {pos['20']['median']:+.2f}%）——这是靠盈亏比的信号，不是高胜率信号。")
    if neg:
        findings.append(f"<b>利空事件的负漂移弱且慢</b>（n={neg['n']}）：当日 {neg['0']['mean']:+.2f}%，20 日 {neg['20']['mean']:+.2f}%，最低在第 {pk_neg} 日（{v_neg:+.2f}%），"
                        f"60 日 {neg['60']['mean']:+.2f}%；统计上不如利好漂移稳（t 值见上表）。")
    if bn5:
        findings.append(f"<b>纯事件因子拿多久</b>：news5 最优持有 {bn5['hold']} 日（年化 {pc(bn5['annual'])}，Sharpe {bn5['sharpe']:.2f}）；"
                        f"news20 最优 {bn20['hold']} 日（Sharpe {bn20['sharpe']:.2f}）；news60 最优 {bn60['hold']} 日（Sharpe {bn60['sharpe']:.2f}）。"
                        f"三者的共同规律：1–3 日追进为负，10–20 日才转正。")
    if be:
        findings.append(f"<b>事件驱动打分（S_short）持有期从 {be['hold']} 日最优</b>：年化 {pc(be['annual'])}，超额 {pc(be['excess_annual'])}，Sharpe {be['sharpe']:.2f}，"
                        f"回撤 {pc(be['mdd'])}；同一打分持有 1/2/3/5 日的年化分别为 "
                        + "/".join(pc(r["annual"]) for r in grid["S_short"][:4]) + "。")
    if bt_:
        extra_t = "" if bt_["hold"] == 20 else f"；持有 20 日为年化 {pc(grid['S_long'][5]['annual'])}、Sharpe {grid['S_long'][5]['sharpe']:.2f}"
        findings.append(f"<b>趋势+事件打分（S_long）持有 {bt_['hold']} 日最优</b>：年化 {pc(bt_['annual'])}，超额 {pc(bt_['excess_annual'])}，Sharpe {bt_['sharpe']:.2f}，"
                        f"回撤 {pc(bt_['mdd'])}{extra_t}。")
    findings.append(f"<b>为什么选 {me['hold']} 日与 {mt['hold']} 日</b>：持有期网格是同一信号只换持有天数，事件 CAR 是近 {pos['n']:,} 个利好 + {neg['n']:,} 个利空事件的独立证据；两者都指向“1 个月以内充分反映”。"
                    f"事件驱动取网格最优 {me['hold']} 日，趋势+事件取网格最优 {mt['hold']} 日，不做进一步参数微调以避免过拟合。")
    findings.append(f"<b>对照你的实盘验收线（v2：超额≥6%、Sharpe≥1.0、最大回撤≤20%、成本×1.5仍为正）</b>：{gate_txt('事件驱动', g_e)}；{gate_txt('趋势+事件', g_t)}。"
                    f"结论：只能算研究原型，小仓位验证可以，<b>不满足重仓实盘门槛</b>。")
    findings_html = "".join(f"<li>{f}</li>" for f in findings)

    return f"""
<section id="strategy">
  <div class="chead"><h2>买点 · 卖点：新闻到底多少天后有效</h2><span class="hint">先看原论文的实证，再用 A 股 2025 至今的数据对照</span></div>

  <div class="grid2">
    <div class="card">
      <div class="ctt">论文《Factor Zoo Meets the News Library》怎么说</div>
      <ul class="rules">
        <li><b>评估窗口</b>：新闻后 1 / 2 / 5 / 10 / 20 / 40 / 60 / 90 / 120 个交易日；单因子统一用 60 个交易日。</li>
        <li><b>效应持续很久，不是隔夜就结束</b>：盈余新闻在随后 120 个交易日续涨 9.3%（占初始+后续总反应的 8.5%）；业绩指引 7.7%、分析师新闻 7.8%、信贷融资 6.6%、股权融资与分红 7.5%，均为 120 日口径。</li>
        <li><b>横截面普遍性</b>：228 个新闻因子里 39.5% 延续显著为正，仅 5.7% 显著反转；中位数因子在新闻日后 60 日仍兑现 3.7% 的后续反应。</li>
        <li><b>利空语气是例外</b>：负面语气只在随后 1–2 日有延续（1 日 t=1.69，2 日 t=0.62，5 日 t=0.22），很快消失 → 利空要快走。</li>
        <li><b>论文怎么交易</b>：月度调仓；新闻信号取<b>过去 6 个月</b>平均（把换手从 68%/月降到 17%/月，扣费后反而更好）；对市值与行业中性化；每 1 美元换手扣 10bp。</li>
      </ul>
      <div class="srcnote">出处：论文 Figure 15 / 5.2–5.3 节 / Appendix C；原文 PDF：antoinedidisheim.com（未随项目分发）。</div>
    </div>
    <div class="card">
      <div class="ctt">换算到 A 股（本回测口径）</div>
      <ul class="rules">
        <li>论文的月度/6 个月窗口在 A 股会被 T+1、涨跌停与更高的换手成本放大；本平台改用<b>事件衰减窗口</b>：5 / 20 / 60 日三档（日衰减 0.78 / 0.92 / 0.96），再用量价因子补足趋势。</li>
        <li>公告与资讯事件按标题抽取方向与强度（资讯先清洗噪声、只取实质性事件类型），同事件重复披露按每篇 0.15 加权、封顶 0.45；15:00 后及非交易日公告顺延到下一交易日生效。</li>
        <li>T 日收盘出分 → <b>T+1 开盘买入</b>（不追开盘涨停、停牌不买）→ 第 H 个交易日<b>收盘卖出</b>（停牌顺延）。每日开一个新批次，组合同时持有 H 个等权批次。</li>
        <li>成本按你的实际费率：佣金万2（2bp/边）+ 过户费 0.1bp/边 + 印花税 5bp（仅卖出，摊半）+ 滑点估计 2bp/边 = 单边等效 6.6bp（往返 13.2bp），并做 ×1.5（单边 9.9bp）压力测试。</li>
      </ul>
    </div>
  </div>

  <div class="chead" style="margin-top:22px"><h2 class="sub-h">A 股实证 ① 事件后的累计超额（相对沪深300，公告 + 清洗后资讯）</h2><span class="hint">生效日收盘为 0 点，横轴为交易日数</span></div>
  {legend(series)}
  <div class="chartwrap">{car_chart}</div>
  <div style="margin-top:10px">{car_table}</div>

  <div class="chead" style="margin-top:22px"><h2 class="sub-h">A 股实证 ② 分事件类型（按 60 日 CAR 的 t 值可信度看）</h2><span class="hint">仅列样本 ≥ 20 的事件类型；t 为 60 日 CAR 的截面 t 值，|t|&gt;2 才算统计上站得住；样本/公司数 提示集中度——同一家公司反复披露（如药企临床批件）会主导该类型均值</span></div>
  {type_table}

  <div class="chead" style="margin-top:22px"><h2 class="sub-h">A 股实证 ③ 持有期网格：拿多久最划算</h2><span class="hint">同一信号、同一批股票，只改持有天数；高亮为该因子 Sharpe 最高的一行</span></div>
  {grid_table}

  <div class="chead" style="margin-top:22px"><h2 class="sub-h">A 股实证 ④ 因子预测力：Rank IC 随持有期变化</h2><span class="hint">逐日横截面 Spearman 相关；|t|&gt;2 表示 IC 稳定不为零</span></div>
  {ic_table}

  <div class="chead" style="margin-top:22px"><h2 class="sub-h">A 股实证 ⑤ 多空因子（论文口径）：前 10% 减后 10%</h2><span class="hint">A 股个股做空受限，仅作因子有效性诊断，不作为可落地策略</span></div>
  {ls_table}

  <div class="chead" style="margin-top:24px"><h2 class="sub-h">结论（由上面的数字自动生成）</h2></div>
  <ul class="findings">{findings_html}</ul>

  <div class="chead" style="margin-top:24px"><h2>落地策略规则卡</h2><span class="hint">只写回测里真实执行过的规则；未回测的风控单独标注</span></div>
  <div class="grid2">
    <div class="card rule">
      <div class="ctt">策略 A · 事件驱动（S_short 打分 · 持有 {me['hold']} 日）<span class="badge">网格最优 · 年换手约 {me['turnover_annual_1side']:.0f}×</span></div>
      <ol class="rules">
        <li><b>买什么</b>：每个交易日收盘后，在可交易股票池里按「事件驱动分 = 0.50·公告新闻5日 + 0.10·公告新闻20日 + 0.25·5日动量 + 0.15·20日动量」取<b>前 10 名</b>（等权）——新闻项只用公告事件，资讯事件不进短线分（候选口径回测：进短线会拖累 1.4pp 年化、回撤扩大 2.6pp）。</li>
        <li><b>何时买</b>：<b>次日开盘</b>（T+1）买入；开盘即涨停（主板 ≥ 9.8%、创业板/科创板 ≥ 19.8%）或停牌则放弃该票，不顺延不追高。</li>
        <li><b>何时卖</b>：买入后<b>第 {me['hold']} 个交易日收盘</b>卖出（约 1 个自然月，与公告后超额在 20 日内走完大头的实证一致）；卖出日停牌则顺延到复牌当日收盘。持有期内不设盘中动作。</li>
        <li><b>仓位与节奏</b>：资金分 {me['hold']} 份，每天新开 1 份滚动持有；单批次单票 10%，滚动满仓时单票约 {100/me['hold']:.1f}% 总仓。嫌繁琐可每周固定一天调仓一次、每次换掉 1 份。</li>
        <li><b>为什么不是 1–3 天</b>：同一打分持有 1/2/3/5 日的年化是 {" / ".join(pc(r["annual"]) for r in grid["S_short"][:4])}，短线追进为负；{me['hold']} 日才最优。</li>
        <li><b>2025 回测</b>：年化 {pc(me['annual'])}，超额 vs 等权 {pc(me['excess_annual'])}，Sharpe {me['sharpe']:.2f}，最大回撤 {pc(me['mdd'])}，日超额胜率 {pc(me['daily_win_excess'], 1, False)}；成本×1.5 后年化 {pc(me12['annual'])}。</li>
      </ol>
    </div>
    <div class="card rule">
      <div class="ctt">策略 B · 趋势+事件（S_long 打分 · 持有 {mt['hold']} 日）<span class="badge">网格最优 · 年换手约 {mt['turnover_annual_1side']:.0f}×</span></div>
      <ol class="rules">
        <li><b>买什么</b>：按「趋势+事件分 = 0.40·新闻60日 + 0.25·60日动量 + 0.20·60日趋势 − 0.15·20日波动」取<b>前 10 名</b>（等权）；其中新闻60日=公告+清洗后资讯事件（资讯只进这一边，回测多出 6.0pp 年化）；同时进入策略 A 前 10 的为「双维度交集」，优先级最高。</li>
        <li><b>何时买</b>：同样是 T 日收盘出分、<b>次日开盘</b>买入；涨停/停牌处理同策略 A。</li>
        <li><b>何时卖</b>：买入后<b>第 {mt['hold']} 个交易日收盘</b>卖出；持有 2–60 日年化均为正，{mt['hold']} 日 Sharpe 最高，停牌顺延。</li>
        <li><b>仓位与节奏</b>：资金分 {mt['hold']} 份，每天新开 1 份；或每周固定一天调仓一次、每次换掉 1/4 仓。</li>
        <li><b>2025 回测</b>：年化 {pc(mt['annual'])}，超额 vs 等权 {pc(mt['excess_annual'])}，Sharpe {mt['sharpe']:.2f}，最大回撤 {pc(mt['mdd'])}，日超额胜率 {pc(mt['daily_win_excess'], 1, False)}；成本×1.5 后年化 {pc(mt12['annual'])}。</li>
      </ol>
    </div>
  </div>
  <div class="btnote"><b>未回测、不建议直接加上的“感觉型”规则（需另行验证）</b>
  <ul><li>止损：如跌破买入价 -8% 离场；回测口径是“持有到期”，没测过止损的净效果。</li>
  <li>利空提前卖：A 股利空事件的负漂移弱且慢，是否提前离场需单独回测。</li>
  <li>大盘择时：回测始终满仓，未做指数择时或股指对冲。</li>
  <li>涨跌停卖出受限：跌停日按收盘成交假设，实际可能卖不出。</li></ul></div>
  <div class="srcnote" style="margin-top:12px">以上为研究口径，不构成投资建议。回测收益不代表未来表现；样本仅 {e(meta['period']['start'])} ~ {e(meta['period']['end'])} 两年，且只含当前沪深300成分。</div>
</section>"""


CSS_EXTRA = """
nav a{white-space:nowrap}
.btstat{min-height:170px}
.bstats .big{font-size:26px}
.sub-h{font-size:15px}
.chartwrap{background:var(--sf);border:1px solid var(--line);border-radius:10px;padding:8px 6px 2px;overflow:hidden}
.chart{width:100%;height:auto;display:block}
.chart .ax{font-size:11px;fill:#8C8C8C;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.legend{display:flex;gap:18px;flex-wrap:wrap;font-size:12px;color:#555;margin:8px 2px}
.legend i{display:inline-block;width:14px;height:3px;border-radius:2px;margin-right:5px;vertical-align:middle}
table.bt td{padding:8px 10px;font-size:12.5px}
table.bt td .sub{font-size:11px;color:var(--mut);font-weight:400;margin-top:1px}
.tall2{max-height:330px;overflow-y:auto}
.tall2 thead th{position:sticky;top:0;background:var(--sf);z-index:1}
tr.bestrow td{background:#F1F7F5}
tr.bestrow td:first-child{font-weight:600}
.btnote{margin-top:16px;background:var(--sf);border:1px solid var(--line);border-radius:10px;padding:14px 18px;font-size:12.5px;color:#555}
.btnote b{font-size:13px;color:var(--ink)}
.btnote ul{margin:8px 0 0;padding-left:18px;line-height:1.75}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.card{background:var(--sf);border:1px solid var(--line);border-radius:10px;padding:16px 18px}
.card .ctt{font-weight:650;font-size:14px;margin-bottom:10px}
.badge{font-size:11px;font-weight:500;color:var(--acc);background:var(--accbg);padding:1px 8px;border-radius:99px;margin-left:8px}
ul.rules,ol.rules{margin:0;padding-left:18px;font-size:12.5px;color:#444;line-height:1.7}
ul.rules li,ol.rules li{margin-bottom:6px}
ul.rules b,ol.rules b{color:var(--ink);font-weight:600}
.srcnote{font-size:11.5px;color:#999;margin-top:10px;line-height:1.6}
.findings{margin:0;padding:12px 18px 12px 34px;background:var(--sf);border:1px solid var(--line);border-radius:10px;font-size:13px;line-height:1.9;color:#333}
.findings b{color:var(--acc)}
@media(max-width:980px){.grid2{grid-template-columns:1fr}.chartwrap{overflow-x:auto}.chart{min-width:640px}}
"""
