import json
import urllib.request

from . import config as C


def load_webhook():
    if not C.FEISHU_ENV.exists():
        raise FileNotFoundError(f"缺少飞书配置: {C.FEISHU_ENV}")
    for line in C.FEISHU_ENV.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("FEISHU_WEBHOOK="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise ValueError("FEISHU_WEBHOOK 未定义")


def build_text(date, ov, short, long_, overlap, stats_short, stats_long, runs):
    def lines(rows, horizon):
        out = []
        zk = "news5" if horizon == "short" else "news60"
        for i, r in enumerate(rows[:5], 1):
            sc = r["short_score"] if horizon == "short" else r["long_score"]
            evs = r["evidence_short"] if horizon == "short" else r["evidence_long"]
            nz = r["z"][zk]
            pos = [e for e in evs if e["polarity"] > 0]
            neg = [e for e in evs if e["polarity"] < 0]
            if nz >= 0.12 and pos:
                tag = "｜" + pos[0]["label"]
            elif nz <= -0.12 and neg:
                tag = "｜拖累:" + neg[0]["label"]
            elif pos:
                tag = "｜" + pos[0]["label"]
            elif neg:
                tag = "｜拖累:" + neg[0]["label"]
            else:
                tag = "｜量价主导"
            out.append(f"{i}. {r['name']}({r['symbol']}) {sc:+.2f}{tag}")
        return "\n".join(out)

    def st(s):
        if not s["n"]:
            return "尚无已结算样本（账本累积中）"
        return f'已结算 {s["n"]} 笔｜胜率 {s["win"]*100:.1f}%｜平均超额 {s["avg_excess"]*100:+.2f}%'

    ov_line = f"沪深300 {ov['close']:.2f}（{ov['pct']:+.2f}%）｜上涨 {ov['up']} / 下跌 {ov['down']}"
    parts = [
        f"【新闻因子工作台 · {date}】",
        ov_line,
        "",
        "▍事件驱动（持有%d日）" % C.SHORT_HOLD,
        lines(short, "short"),
        "",
        "▍趋势+事件（持有%d日）" % C.LONG_HOLD,
        lines(long_, "long"),
    ]
    if overlap:
        parts += ["", "▍双维度交集：" + "、".join(f"{r['name']}({r['symbol']})" for r in overlap[:8])]
    parts += [
        "",
        f"▍历史账本（累计运行 {len(runs)} 天）",
        "事件驱动：" + st(stats_short),
        "趋势+事件：" + st(stats_long),
        "",
        "仅供研究，不构成投资建议。完整看板见本地 output/dashboard.html",
    ]
    return "\n".join(parts)


def send_text(text, dry=False, webhook=None):
    if dry:
        return {"dry": True, "text": text}
    url = webhook or load_webhook()
    payload = {"msg_type": "text", "content": {"text": text}}
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read().decode("utf-8", "replace")
    try:
        res = json.loads(body)
    except json.JSONDecodeError:
        return {"ok": False, "raw": body[:200]}
    return {"ok": res.get("code") == 0 or res.get("StatusCode") == 0, "resp": res}
