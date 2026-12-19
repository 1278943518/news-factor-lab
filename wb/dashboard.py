import html
import json
from datetime import datetime

from . import config as C
from . import bt_view


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def pct(v, digits=2, sign=True):
    if v is None:
        return "—"
    s = f"{v * 100:+.{digits}f}%" if sign else f"{v * 100:.{digits}f}%"
    return s


def pctpt(v, digits=2):
    if v is None:
        return "—"
    return f"{v:+.{digits}f}%"


def cls_of(v):
    if v is None:
        return "flat"
    return "up" if v > 0 else ("down" if v < 0 else "flat")


def catalyst(r, horizon):
    evs = r["evidence_short"] if horizon == "short" else r["evidence_long"]
    nz = r["z"]["news5"] if horizon == "short" else r["z"]["news60"]
    pos = [e for e in evs if e["polarity"] > 0]
    neg = [e for e in evs if e["polarity"] < 0]
    if nz >= 0.12 and pos:
        e = pos[0]
        tone, label = "pos", e["label"]
    elif nz <= -0.12 and neg:
        e = neg[0]
        tone, label = "neg", "拖累 · " + e["label"]
    elif pos and not neg:
        e, tone, label = pos[0], "pos", pos[0]["label"]
    elif neg and not pos:
        e, tone, label = neg[0], "neg", "拖累 · " + neg[0]["label"]
    elif neg:
        e = neg[0]
        tone, label = "neg", "拖累 · " + e["label"]
    elif pos:
        e = pos[0]
        tone, label = "pos", e["label"]
    else:
        return '<span class="none">无新事件 · 量价主导</span>'
    title = e["title"] if len(e["title"]) <= 22 else e["title"][:21] + "…"
    return f'<span class="chip {tone}">{esc(label)}</span><span class="ct">{esc(title)}</span>'


def ev_html(e):
    tone = "pos" if e["polarity"] > 0 else "neg"
    return (f'<li><span class="dot {tone}"></span>'
            f'<div><div class="et">{esc(e["label"])} <span class="w">{e["weight"]:+.2f}</span>'
            f'<span class="src">{"公告" if e["source"] == "ann" else "资讯"}</span></div>'
            f'<a class="eh" href="{esc(e["url"])}" target="_blank" rel="noopener">{esc(e["title"])}</a>'
            f'<div class="ed">{esc(e["published"])}</div></div></li>')


def picks_table(rows, horizon):
    tr = []
    for r in rows:
        sc = r["short_score"] if horizon == "short" else r["long_score"]
        rk = r["rank_short"] if horizon == "short" else r["rank_long"]
        ind = r["industry"] if r["industry"] not in ("", "—", "未分类") else ""
        sub = f"{esc(ind)} · {esc(r['symbol'])}" if ind else esc(r["symbol"])
        z = r["z"]
        if horizon == "short":
            zs = f'新闻5日 {z["news5"]:+.2f} · 动量5日 {z["mom5"]:+.2f}'
        else:
            zs = f'新闻60日 {z["news60"]:+.2f} · 动量60日 {z["mom60"]:+.2f}'
        tr.append(
            f'<tr class="pick" data-sym="{esc(r["symbol"])}">'
            f'<td class="rk">{rk}</td>'
            f'<td><div class="nm">{esc(r["name"])}</div><div class="sub">{sub}</div></td>'
            f'<td class="num">{r["price"]:.2f}<div class="sub {cls_of(r["pct"])}">{pctpt(r["pct"])}</div></td>'
            f'<td class="num sc">{sc:+.2f}<div class="sub">{zs}</div></td>'
            f'<td class="cat">{catalyst(r, horizon)}</td></tr>')
    return "".join(tr)


def stat_block(title, sub, st, color):
    if not st["n"]:
        return (f'<div class="stat"><div class="stt">{title}</div><div class="sts">{sub}</div>'
                f'<div class="empty">尚无已结算样本<br><span>自起跑日起逐日累积</span></div></div>')
    return (f'<div class="stat"><div class="stt">{title}</div><div class="sts">{sub}</div>'
            f'<div class="big num" style="color:{color}">{st["avg"]*100:+.2f}%</div>'
            f'<div class="stsmall">平均单笔收益 · 样本 {st["n"]} 笔</div>'
            f'<div class="kv"><span>胜率 <b>{st["win"]*100:.1f}%</b></span>'
            f'<span>跑赢沪深300 <b>{st["excess_win"]*100:.1f}%</b></span>'
            f'<span>平均超额 <b class="{cls_of(st["avg_excess"])}">{st["avg_excess"]*100:+.2f}%</b></span></div></div>')


def build(date, meta, overview, short, long, overlap, rows, closed_rows, stats_short, stats_long, runs):
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    ov = overview
    # ---------- 全市场打分表
    all_tr = []
    for r in sorted(rows, key=lambda x: x["rank_short"]):
        z = r["z"]
        all_tr.append(
            f'<tr class="pick" data-sym="{esc(r["symbol"])}">'
            f'<td class="mono">{esc(r["symbol"])}</td><td>{esc(r["name"])}</td><td class="sub2">{esc(r["industry"])}</td>'
            f'<td class="num">{r["price"]:.2f}</td><td class="num {cls_of(r["pct"])}">{pctpt(r["pct"])}</td>'
            f'<td class="num b">{r["short_score"]:+.2f}</td><td class="num">{r["rank_short"]}</td>'
            f'<td class="num b">{r["long_score"]:+.2f}</td><td class="num">{r["rank_long"]}</td>'
            f'<td class="num">{r["news5"]:+.2f}</td><td class="num">{r["news60"]:+.2f}</td>'
            f'<td class="num">{r["mom60"]*100:+.1f}%</td><td class="num">{r["vol20"]*100:.1f}%</td>'
            f'<td class="num">{r["ev_short_n"]}/{r["ev_long_n"]}</td></tr>')

    # ---------- 历史账本表
    hist_tr = []
    for p in closed_rows[:24]:
        hz = f"事件驱动·{C.SHORT_HOLD}日" if p["horizon"] == "short" else f"趋势+事件·{C.LONG_HOLD}日"
        hist_tr.append(
            f'<tr><td class="mono">{esc(p["date"])}</td><td>{hz}</td><td>{esc(p["name"])} <span class="sub2">{esc(p["symbol"])}</span></td>'
            f'<td class="num">{p["score"]:+.2f}</td><td class="mono">{esc(p["entry_date"])}</td><td class="mono">{esc(p["exit_date"])}</td>'
            f'<td class="num {cls_of(p["ret"])}">{p["ret"]*100:+.2f}%</td><td class="num {cls_of(p["excess"])}">{p["excess"]*100:+.2f}%</td></tr>')
    hist_html = ("".join(hist_tr) if hist_tr else
                 '<tr><td colspan="8" class="empty">尚无已结算记录。信号账本自起跑日起逐日累积：事件驱动持有 ' + str(C.SHORT_HOLD) + ' 个交易日、趋势+事件持有 ' + str(C.LONG_HOLD) + ' 个交易日后自动结算并计入战绩。</td></tr>')

    overlap_html = "".join(
        f'<span class="ochip" data-sym="{esc(r["symbol"])}"><b>{esc(r["name"])}</b> {esc(r["symbol"])} '
        f'<i>短 #{r["rank_short"]} · 长 #{r["rank_long"]}</i></span>' for r in overlap) or '<span class="none">今日无同时进入双维度前 60 名的股票</span>'

    inds = "".join(
        f'<div class="ind"><span>{esc(x["industry"])}</span><b class="{cls_of(x["avg"])}">{x["avg"]:+.2f}%</b>'
        f'<i>{x["n"]}只</i></div>' for x in ov["ind_top"])
    strip_html = (f'<div class="strip"><span class="strip-t">行业今日均涨</span>{inds}</div>'
                  if inds else "")

    diag = meta.get("diag", "")
    rows_for_js = []
    for r in rows:
        rows_for_js.append({
            "symbol": r["symbol"], "name": r["name"], "industry": r["industry"],
            "price": r["price"], "pct": r["pct"], "short": round(r["short_score"], 2),
            "long": round(r["long_score"], 2), "rs": r["rank_short"], "rl": r["rank_long"],
            "z": r["z"], "evs": r["evidence_short"], "evl": r["evidence_long"],
            "n5": r["news5"], "n60": r["news60"],
        })
    blob = json.dumps(rows_for_js, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

    bt = bt_view.load_bt()
    if bt:
        bt_html = bt_view.backtest_section(bt) + bt_view.strategy_section(bt)
        bt_nav = '<a href="#backtest">2025回测</a><a href="#strategy">买卖策略</a>'
        css = CSS + bt_view.CSS_EXTRA
        bt_method = (f'<div><h3>历史回测（2025-01 至今）</h3><p>用东财公告库全量翻页（2024-06 起）的 {bt["meta"]["data"]["ann_count"]:,} 条公告 + 腾讯自选股个股资讯（2025-01 起深翻页）的 {bt["meta"]["data"].get("news_count", 0):,} 条资讯标题抽事件，'
                     f'配合腾讯前复权日K，区间 {esc(bt["meta"]["period"]["start"])} ~ {esc(bt["meta"]["period"]["end"])}；'
                     f'T 日收盘出分、T+1 开盘买入、持有 H 日收盘卖出，单边成本 {bt["meta"]["cost"]["single_bps"]:.1f}bp（用户实际佣金万2，压力测试 {bt["meta"]["cost"]["single_bps"]*1.5:.1f}bp），'
                     f'开盘涨停/停牌不买、卖出停牌顺延。样本为当前沪深300成分，存在幸存者偏差；新闻为标题级规则抽取（免费历史源无正文语义）。</p></div>')
    else:
        bt_html, bt_nav, css, bt_method = "", "", CSS, ""

    html_doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>新闻因子工作台 · A股 · {esc(date)}</title>
<script async src="https://cdn.jsdelivr.net/npm/@tencent-ai/workbuddy-analytics@latest/lib/analytics.global.js"></script>
<link rel="manifest" href="./manifest.json"><link rel="apple-touch-icon" href="./icon-192.png">
<style>{css}</style></head>
<body>
<header class="top"><div class="shell bar">
  <div class="brand"><span class="mark"><i></i><i></i><i></i><i></i></span>新闻因子工作台<span class="sep">/</span><span class="mkt">A股</span></div>
  <nav><a href="#today">今日信号</a><a href="#ledger">历史账本</a>{bt_nav}<a href="#all">全市场打分</a><a href="#method">方法口径</a></nav>
  <span class="tag">研究工具 · 非投资建议</span>
</div></header>
<main class="shell">

<section class="lead">
  <div class="lead-l">
    <div class="date">{esc(date)} 收盘后 · 数据生成 {esc(now)}</div>
    <h1>沪深300 <span class="num">{ov['close']:.2f}</span> <em class="{cls_of(ov['pct'])}">{ov['pct']:+.2f}%</em></h1>
    <div class="lead-sub">近 5 日 <b class="{cls_of(ov['chg5'])}">{pctpt(ov['chg5'])}</b> · 近 20 日 <b class="{cls_of(ov['chg20'])}">{pctpt(ov['chg20'])}</b>
      · 成分股上涨 <b class="up">{ov['up']}</b> / 下跌 <b class="down">{ov['down']}</b> / 平 {ov['flat']}</div>
  </div>
  <div class="lead-r">
    <div class="m"><span>可评分</span><b>{ov['scored']}<i>/{ov['total']}</i></b></div>
    <div class="m"><span>今日新增资讯</span><b>{meta.get('articles_new', 0)}</b></div>
    <div class="m"><span>今日新增事件</span><b>{meta.get('events_new', 0)}</b></div>
    <div class="m"><span>累计运行</span><b>{len(runs)}<i> 天</i></b></div>
  </div>
</section>

{strip_html}

<section id="today">
  <div class="cols">
    <div class="col">
      <div class="chead"><h2>事件驱动关注</h2><span class="hint">持有 {C.SHORT_HOLD} 个交易日 · 新闻 5 日 + 5/20 日动量主导 · 回测最优持有期</span></div>
      <table class="picks"><thead><tr><th>#</th><th>名称 / 行业</th><th class="num">现价 / 涨跌</th><th class="num">事件驱动分</th><th>核心催化</th></tr></thead>
      <tbody>{picks_table(short, "short")}</tbody></table>
    </div>
    <div class="col">
      <div class="chead"><h2>趋势+事件关注</h2><span class="hint">持有 {C.LONG_HOLD} 个交易日 · 新闻 60 日 + 60 日动量/趋势主导 · 回测最优持有期</span></div>
      <table class="picks"><thead><tr><th>#</th><th>名称 / 行业</th><th class="num">现价 / 涨跌</th><th class="num">趋势+事件分</th><th>核心催化</th></tr></thead>
      <tbody>{picks_table(long, "long")}</tbody></table>
    </div>
  </div>
  <div class="overlap"><span class="ot">双维度交集 <i>事件驱动与趋势+事件同时进入前 {C.OVERLAP_RANK} 名</i></span>{overlap_html}</div>
</section>

<section id="ledger">
  <div class="chead"><h2>历史账本</h2><span class="hint">每个交易日的推荐都落账，用后续真实行情结算，逐日累积胜率与超额</span></div>
  <div class="stats">
    {stat_block("事件驱动 · 20 日", "信号日次日开盘买入，第 20 个交易日收盘卖出", stats_short, "var(--up)")}
    {stat_block("趋势+事件 · 10 日", "信号日次日开盘买入，第 10 个交易日收盘卖出", stats_long, "var(--up)")}
    <div class="stat note-stat"><div class="stt">账本说明</div>
      <div class="sts">基准为沪深300同区间同口径收益</div>
      <div class="empty" style="text-align:left">· 未扣交易成本，仅衡量选股能力<br>· 只统计已到期的推荐，未到期保持 open<br>· 样本积累越多，参考价值越高</div></div>
  </div>
  <div class="tablewrap"><table class="hist"><thead><tr><th>信号日</th><th>组合</th><th>证券</th><th class="num">信号分</th><th>买入日</th><th>卖出日</th><th class="num">收益</th><th class="num">超额</th></tr></thead>
  <tbody>{hist_html}</tbody></table></div>
</section>

{bt_html}

<section id="all">
  <div class="chead"><h2>全市场打分</h2><span class="hint">共 {len(rows)} 只 · 点击任意行查看因子拆解与新闻证据</span>
    <div class="search"><input id="q" type="search" placeholder="输入代码或名称筛选，如 600519 / 茅台" autocomplete="off"><span id="qn"></span></div></div>
  <div class="tablewrap tall"><table class="all"><thead><tr><th>代码</th><th>名称</th><th>行业</th><th class="num">现价</th><th class="num">涨跌</th><th class="num">事件驱动分</th><th class="num">驱动排名</th><th class="num">趋势+事件分</th><th class="num">趋势排名</th><th class="num">新闻5日</th><th class="num">新闻60日</th><th class="num">60日动量</th><th class="num">20日波动</th><th class="num">事件 短/长</th></tr></thead>
  <tbody>{''.join(all_tr)}</tbody></table></div>
</section>

<section id="method">
  <div class="chead"><h2>方法口径</h2><span class="hint">本页所有数字可由 run_daily.py 重跑复现</span></div>
  <div class="method">
    <div><h3>股票池</h3><p>东财「{esc(C.UNIVERSE_NAME)}」，每日实时取成分与快照；剔除 ST / 退市 / 停牌无价 / 成交额低于 5 千万 / K 线不足 65 根的证券。基准为沪深300指数。</p></div>
    <div><h3>数据来源（免费公开源）</h3><p>行情快照与成分：东方财富/新浪；日 K（前复权）：腾讯行情；个股新闻：东方财富资讯搜索 + 腾讯自选股个股资讯（历史回补至 2025-01）；公告：东方财富公告库。同步抓取，原始标题与链接全程留档入库。</p></div>
    <div><h3>新闻因子</h3><p>每条标题（公告/资讯）归为 30 余类事件（业绩、回购、增减持、重组、处罚、解禁等），带方向与强度：每日新条目优先用 DeepSeek 语义打分（输出事件类型/方向/强度 0–1），历史回测与语义不可用时用规则词典兜底；公告权重高于资讯（1.0 vs 0.85）。资讯源须先清洗（剔除研报/盘面点评/互动问答，公司名须为主语）且只取实质性事件类型（中标/战略合作/专利/调研/评级等例行快讯不计入资讯事件），公告库全量抽取。同一事件多篇报道按 0.15/篇累加、封顶 0.45。按交易日衰减：事件驱动 5 日（0.78^天）、趋势 60 日（0.96^天）。</p></div>
    <div><h3>量价因子与合成</h3><p>事件驱动分（S_short）= 0.50·新闻5日 + 0.10·新闻20日 + 0.25·5日动量 + 0.15·20日动量；趋势+事件分（S_long）= 0.40·新闻60日 + 0.25·60日动量 + 0.20·60日趋势 − 0.15·20日波动。持有期由 2025 回测的持有期网格确定（事件驱动 {C.SHORT_HOLD} 日、趋势+事件 {C.LONG_HOLD} 日）。新闻分来源不同：事件驱动分的新闻 5/20 日只用公告事件，趋势+事件分的新闻 60 日用公告 + 清洗后资讯（资讯只进长线一侧）。各因子先做横截面稳健标准化（中位数/MAD，截尾 ±3）。</p></div>
    <div><h3>时点规则</h3><p>15:00 前发布的资讯按当日生效，盘后发布的归入下一交易日；只用信号日收盘前已可见的信息。信号日收盘后出榜，次日开盘成交，持有到期收盘卖出，与账本结算口径一致。</p></div>
    {bt_method}
    <div><h3>已知局限</h3><p>① 成分股为当前名单，历史回看存在幸存者偏差，回测收益偏乐观，仅作相对比较；② 历史新闻来自腾讯自选股个股资讯（2025-01 起），标题级规则抽取、无正文语义，原始资讯混有研报摘要/软文/例行快讯（已做清洗与类型限定，但该筛选基于同一样本诊断得出，存在样本内选择偏差）；语义打分只对启用后的每日新文章生效，历史回测未用大模型；③ 词典规则会漏判与误判；④ 回测已扣成本并处理涨停/停牌不可成交，但未模拟冲击成本、跌停卖不出与盘中滑点差异；⑤ 不构成投资建议。</p></div>
  </div>
  <div class="diag">{diag}</div>
</section>

<footer><span>新闻因子工作台 · 数据截止 {esc(date)}</span><span>仅供研究 · 非投资建议</span></footer>
</main>

<aside id="drawer" class="drawer" aria-hidden="true">
  <button class="x" id="dx">关闭</button>
  <div id="dbody"></div>
</aside>
<script>const WB={blob};</script>
<script>{JS}</script>
</body></html>"""
    return html_doc


CSS = """
:root{--bg:#F7F7F7;--sf:#FFFFFF;--line:#E8E8E8;--ink:#1F1F1F;--mut:#8C8C8C;--acc:#115E53;--accbg:#EAF3F1;--up:#C8362E;--down:#1F7A4D;--pos:#C8362E;--neg:#1F7A4D}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
.num,.mono{font-variant-numeric:tabular-nums}
.shell{max-width:1280px;margin:0 auto;padding:0 24px}
.up{color:var(--up)}.down{color:var(--down)}.flat{color:var(--mut)}
.top{background:var(--sf);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:20}
.bar{display:flex;align-items:center;gap:28px;height:56px}
.brand{display:flex;align-items:center;gap:8px;font-weight:700;font-size:15px;white-space:nowrap}
.brand .sep{color:#ccc;font-weight:400}.brand .mkt{color:var(--mut);font-weight:500}
.mark{display:inline-flex;align-items:flex-end;gap:2px;width:26px;height:26px;background:var(--acc);border-radius:7px;padding:5px 5px 6px}
.mark i{display:block;width:3px;background:#fff;border-radius:1px}.mark i:nth-child(1){height:5px}.mark i:nth-child(2){height:9px}.mark i:nth-child(3){height:7px}.mark i:nth-child(4){height:12px}
nav{display:flex;gap:22px;flex:1}nav a{color:var(--mut);text-decoration:none;font-size:13px}nav a:hover{color:var(--ink)}
.tag{font-size:12px;color:#8a6d1a;background:#FBF3DD;border:1px solid #F0E2B6;padding:2px 10px;border-radius:99px;white-space:nowrap}
.lead{display:flex;justify-content:space-between;gap:24px;padding:34px 0 20px;flex-wrap:wrap}
.date{font-size:12px;color:var(--mut);letter-spacing:.02em}
h1{font-size:30px;margin:8px 0 8px;font-weight:650;letter-spacing:-.01em}
h1 em{font-style:normal;font-size:18px;font-weight:600;margin-left:6px}
.lead-sub{font-size:13px;color:#555}.lead-sub b{font-weight:600}
.lead-r{display:flex;gap:0;align-items:stretch;background:var(--sf);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.lead-r .m{padding:14px 20px;border-left:1px solid var(--line);min-width:108px;display:flex;flex-direction:column;justify-content:center}
.lead-r .m:first-child{border-left:0}
.lead-r .m span{font-size:12px;color:var(--mut)}
.lead-r .m b{font-size:22px;font-weight:650;font-variant-numeric:tabular-nums;line-height:1.3}
.lead-r .m b i{font-style:normal;font-size:12px;color:var(--mut);font-weight:400}
.strip{display:flex;align-items:center;gap:18px;padding:10px 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line);font-size:12.5px;flex-wrap:wrap}
.strip-t{color:var(--mut)}.ind{display:flex;gap:6px;align-items:baseline}.ind b{font-weight:600}.ind i{font-style:normal;color:#aaa;font-size:11px}
section{padding:30px 0 6px}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:28px}
.chead{display:flex;align-items:baseline;gap:12px;margin-bottom:10px;flex-wrap:wrap}
h2{font-size:17px;margin:0;font-weight:650}
.hint{font-size:12px;color:var(--mut)}
table{border-collapse:collapse;width:100%}
th{font-size:12px;color:var(--mut);font-weight:500;text-align:left;padding:8px 8px;border-bottom:1px solid #DDD;white-space:nowrap}
td{padding:10px 8px;border-bottom:1px solid var(--line);vertical-align:middle}
th.num,td.num{text-align:right}
tbody.picks tr.pick,.all tr.pick{cursor:pointer}
tr.pick:hover td{background:#FAFAFA}
.rk{width:22px;color:var(--mut);font-size:12px;font-variant-numeric:tabular-nums}
.nm{font-weight:600}.sub{font-size:12px;color:var(--mut);font-weight:400;margin-top:2px}.sub2{font-size:12px;color:var(--mut)}
td.sc{font-size:15px;font-weight:650;color:var(--acc);white-space:nowrap}
td.cat{font-size:12.5px;line-height:1.5}
.chip{display:inline-block;font-size:11px;padding:1px 6px;border-radius:4px;margin-right:5px;white-space:nowrap;font-weight:500}
.chip.pos{color:var(--pos);background:#FBEDEC}.chip.neg{color:var(--neg);background:#E9F4EE}
.ct{color:#444}.none{color:#aaa;font-size:12px}
.overlap{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:22px;padding-top:16px;border-top:1px solid var(--line)}
.ot{font-size:13px;font-weight:600}.ot i{font-style:normal;font-weight:400;font-size:12px;color:var(--mut);margin-left:6px}
.ochip{display:inline-flex;align-items:baseline;gap:6px;padding:5px 10px;border:1px solid var(--line);border-radius:7px;background:var(--sf);font-size:12.5px;cursor:pointer}
.ochip:hover{border-color:#bbb}.ochip i{font-style:normal;color:var(--mut);font-size:11.5px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin-bottom:16px}
.stat{background:var(--sf);border:1px solid var(--line);border-radius:10px;padding:16px 18px;min-height:148px}
.stt{font-size:14px;font-weight:650}.sts{font-size:12px;color:var(--mut);margin-top:2px;min-height:18px}
.big{font-size:28px;font-weight:650;margin-top:10px;line-height:1.2}
.stsmall{font-size:12px;color:var(--mut);margin-top:2px}
.kv{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:#555;margin-top:10px}.kv b{font-weight:600}
.empty{color:#999;font-size:12.5px;padding:18px 0;text-align:center}.empty span{font-size:11.5px;color:#bbb}
.note-stat{background:transparent;border-style:dashed}
.tablewrap{background:var(--sf);border:1px solid var(--line);border-radius:10px;overflow:auto}
.tablewrap.tall{max-height:560px;overflow-y:auto}
.tablewrap.tall thead th{position:sticky;top:0;background:var(--sf);z-index:1}
table.hist td,table.all td{padding:9px 10px;font-size:13px}
table.all td.mono{font-size:12.5px}
table.all th{cursor:default}
td.b{font-weight:650;color:var(--acc)}
.search{margin-left:auto;display:flex;align-items:center;gap:8px}
.search input{width:250px;padding:6px 10px;border:1px solid #DDD;border-radius:7px;font:inherit;font-size:13px;outline:none;background:var(--sf)}
.search input:focus{border-color:var(--acc)}
#qn{font-size:12px;color:var(--mut);min-width:44px}
.method{display:grid;grid-template-columns:repeat(3,1fr);gap:14px 28px}
.method h3{font-size:13px;margin:0 0 4px;font-weight:650}
.method p{margin:0;font-size:12.5px;color:#555;line-height:1.65}
.diag{margin-top:18px;font-size:12px;color:var(--mut);border-top:1px solid var(--line);padding-top:12px}
footer{display:flex;justify-content:space-between;padding:26px 0 40px;font-size:12px;color:#999;flex-wrap:wrap;gap:8px}
.drawer{position:fixed;top:0;right:0;width:min(460px,100vw);height:100vh;background:var(--sf);border-left:1px solid var(--line);transform:translateX(102%);transition:transform .2s ease;z-index:40;overflow-y:auto;padding:22px 24px 40px;box-shadow:-12px 0 32px rgba(0,0,0,.06)}
.drawer.open{transform:translateX(0)}
.drawer .x{position:sticky;top:0;float:right;background:var(--sf);border:1px solid #DDD;border-radius:7px;padding:4px 12px;font:inherit;font-size:12px;cursor:pointer;z-index:2}
.dh{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap;padding-right:56px}
.dh h3{margin:0;font-size:20px;font-weight:650}.dh span{color:var(--mut);font-size:12.5px}
.dprice{font-size:26px;font-weight:650;margin:12px 0 2px}.dprice em{font-style:normal;font-size:15px;margin-left:8px}
.dgrid{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:16px 0}
.dbox{border:1px solid var(--line);border-radius:9px;padding:11px 13px}
.dbox span{display:block;font-size:11.5px;color:var(--mut)}.dbox b{font-size:20px;font-weight:650;font-variant-numeric:tabular-nums}
.dbox i{font-style:normal;font-size:11.5px;color:var(--mut);display:block;margin-top:2px}
.dsec{margin-top:20px}.dsec h4{font-size:13px;margin:0 0 8px;color:#333}
.fbar{display:flex;align-items:center;gap:8px;font-size:12px;margin:5px 0}
.fbar label{width:72px;color:var(--mut);flex:none}
.fbar .track{flex:1;height:6px;background:#F0F0F0;border-radius:3px;position:relative;overflow:hidden}
.fbar .fill{position:absolute;top:0;height:6px;border-radius:3px;background:var(--acc);opacity:.75}
.fbar .fill.neg{background:#9E9E9E}
.fbar b{width:46px;text-align:right;font-variant-numeric:tabular-nums;font-weight:600}
.dsec ul{list-style:none;margin:0;padding:0}
.dsec li{display:flex;gap:9px;padding:9px 0;border-bottom:1px solid var(--line)}
.dot{width:7px;height:7px;border-radius:50%;margin-top:6px;flex:none}.dot.pos{background:var(--pos)}.dot.neg{background:var(--neg)}
.et{font-size:12px;color:#555}.et .w{font-weight:600;margin-left:4px}.et .src{color:#999;margin-left:6px;font-size:11px}
.eh{display:block;font-size:13px;color:var(--ink);text-decoration:none;line-height:1.5;margin-top:2px}.eh:hover{color:var(--acc);text-decoration:underline}
.ed{font-size:11.5px;color:#aaa;margin-top:2px}
.dnote{font-size:11.5px;color:#999;margin-top:18px;line-height:1.6;border-top:1px solid var(--line);padding-top:12px}
@media(max-width:980px){.cols{grid-template-columns:minmax(0,1fr)}.col{min-width:0;overflow-x:auto}.stats{grid-template-columns:1fr}.method{grid-template-columns:1fr}.lead-r{width:100%}.lead-r .m{flex:1;min-width:0;padding:12px}.bar{gap:14px}nav{gap:14px;overflow:auto}.tag{display:none}}
@media(max-width:640px){.shell{padding:0 16px}h1{font-size:24px}.lead-r{flex-wrap:wrap}.lead-r .m{flex:1 1 45%;border-left:0;border-top:1px solid var(--line)}.search{margin-left:0;width:100%}.search input{width:100%}}
"""

JS = """
const $=s=>document.querySelector(s), $$=s=>document.querySelectorAll(s);
const byS={};WB.forEach(r=>byS[r.symbol]=r);
const f2=v=>(v>=0?'+':'')+(v*100).toFixed(2)+'%';
const fc=v=>v>0?'up':(v<0?'down':'flat');
function fbar(label,v){const w=Math.min(Math.abs(v)/3,1)*50;const style=v>=0?`left:50%;width:${w}%`:`left:${50-w}%;width:${w}%`;
 return `<div class="fbar"><label>${label}</label><div class="track"><div class="fill ${v<0?'neg':''}" style="${style}"></div></div><b>${v>=0?'+':''}${v.toFixed(2)}</b></div>`}
function evList(evs){if(!evs||!evs.length)return '<div class="none" style="padding:8px 0">窗口内无该类事件</div>';
 return '<ul>'+evs.map(e=>{const t=e.polarity>0?'pos':'neg';return `<li><span class="dot ${t}"></span><div><div class="et">${e.label} <span class="w">${e.weight>=0?'+':''}${e.weight.toFixed(2)}</span><span class="src">${e.source==='ann'?'公告':'资讯'}</span></div><a class="eh" href="${e.url}" target="_blank" rel="noopener">${e.title}</a><div class="ed">${e.published}</div></div></li>`}).join('')+'</ul>'}
function openDrawer(sym){const r=byS[sym];if(!r)return;const z=r.z;
 $('#dbody').innerHTML=`<div class="dh"><h3>${r.name}</h3><span>${r.symbol} · ${r.industry}</span></div>
 <div class="dprice">${r.price.toFixed(2)}<em class="${fc(r.pct)}">${r.pct==null?'':(r.pct>=0?'+':'')+r.pct.toFixed(2)+'%'}</em></div>
 <div class="dgrid"><div class="dbox"><span>事件驱动分 · 排名</span><b>${r.short>=0?'+':''}${r.short.toFixed(2)}</b><i>第 ${r.rs} 名 / ${WB.length}</i></div>
 <div class="dbox"><span>趋势+事件分 · 排名</span><b>${r.long>=0?'+':''}${r.long.toFixed(2)}</b><i>第 ${r.rl} 名 / ${WB.length}</i></div></div>
 <div class="dsec"><h4>因子拆解（稳健 z 分，截尾 ±3）</h4>
 ${fbar('新闻 5 日',z.news5)}${fbar('新闻 20 日',z.news20)}${fbar('新闻 60 日',z.news60)}
 ${fbar('5 日动量',z.mom5)}${fbar('20 日动量',z.mom20)}${fbar('60 日动量',z.mom60)}${fbar('60 日趋势',z.trend60)}${fbar('20 日波动',z.vol20)}</div>
 <div class="dsec"><h4>事件驱动证据（近 5 个交易日事件，新闻分 ${r.n5>=0?'+':''}${r.n5.toFixed(2)}）</h4>${evList(r.evs)}</div>
 <div class="dsec"><h4>趋势证据（近 60 个交易日事件，新闻分 ${r.n60>=0?'+':''}${r.n60.toFixed(2)}）</h4>${evList(r.evl)}</div>
 <div class="dnote">评分为横截面相对排名，不是涨跌预测。点击标题跳转原始报道/公告。</div>`;
 $('#drawer').classList.add('open');$('#drawer').setAttribute('aria-hidden','false')}
function closeDrawer(){$('#drawer').classList.remove('open');$('#drawer').setAttribute('aria-hidden','true')}
document.addEventListener('click',e=>{const tr=e.target.closest('.pick,.ochip');if(tr){openDrawer(tr.dataset.sym)}});
$('#dx').addEventListener('click',closeDrawer);
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDrawer()});
const q=$('#q');q.addEventListener('input',()=>{const v=q.value.trim().toLowerCase();let n=0;
 $$('table.all tbody tr').forEach(tr=>{const r=byS[tr.dataset.sym];const hit=!v||r.symbol.includes(v)||r.name.toLowerCase().includes(v)||r.industry.toLowerCase().includes(v);tr.style.display=hit?'':'none';if(hit)n++});
 $('#qn').textContent=v?n+' 只':''});
"""


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
