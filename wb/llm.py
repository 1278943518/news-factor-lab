"""DeepSeek 语义事件打分：用大模型把「公司名 + 标题」判成带方向与强度的结构化事件。

配置来自 ~/.workbuddy/secrets/deepseek.env（DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL），
密钥不写入代码与数据库。

设计要点：
- 每次只喂标题（公告/资讯），批量 20 条，强制输出 JSON 数组；
- 事件类型复用 extract.RULES 的词表（34 类），方向 d∈{-1,0,1}，强度 s∈[0,1]；
- 任何失败（超时/限流/解析失败）都不抛给主流程：返回空结果，主流程自动退回词典规则；
- 只给「本次新入库」的资讯/公告用，不重跑历史全量。
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import extract

ENV_PATH = Path.home() / ".workbuddy" / "secrets" / "deepseek.env"
BATCH = 20
MAX_RETRY = 5

# 事件词表（沿用规则引擎的 type → (方向, 基础权重, 中文名)）
TYPE_META = {}
for _t, _p, _w, _label, _pat, _veto in extract.RULES:
    if _t not in TYPE_META and _t != "other":
        TYPE_META[_t] = (_p, _w, _label)

_TYPES_BRIEF = "、".join(f"{t}({lab})" for t, (_p, _w, lab) in TYPE_META.items())


def load_env():
    if not ENV_PATH.exists():
        return None
    kv = {}
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    key, base = kv.get("DEEPSEEK_API_KEY"), kv.get("DEEPSEEK_BASE_URL")
    if not key or not base:
        return None
    return {"key": key, "base": base.rstrip("/"), "model": kv.get("DEEPSEEK_MODEL") or "DeepSeek-V4.1-Flash"}


def _chat(cfg, messages, max_tokens=1400, temperature=0.0, timeout=60):
    """调用 OpenAI 兼容 /chat/completions，带限流/网络重试。返回 (content, usage) 或 (None, err)。"""
    body = {"model": cfg["model"], "messages": messages, "max_tokens": max_tokens,
            "temperature": temperature, "stream": False}
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    last = ""
    for attempt in range(MAX_RETRY):
        try:
            req = urllib.request.Request(cfg["base"] + "/chat/completions", data=data, headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + cfg["key"]})
            resp = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore"))
            return (resp["choices"][0]["message"]["content"] or ""), resp.get("usage") or {}
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code} {e.read().decode('utf-8', 'ignore')[:120]}"
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(2.0 * (attempt + 1) * (attempt + 1))
                continue
            break
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__} {str(e)[:100]}"
            time.sleep(1.0 * (attempt + 1))
    return None, last


SYSTEM = (
    "你是A股事件驱动研究员。给你若干条「公司 + 标题」（可能是公告或资讯标题），"
    "判断每条是否包含对该公司股价有实质影响的公司级事件。\n"
    "只依据标题判断；标题没提到该公司、只是行业/板块泛泛而谈、券商观点/评级软文、盘面复盘、"
    "基金/ETF 营销、他人公司新闻 → d=0。\n"
    "同一标题只取最主要的一个事件。\n"
    "事件类型只能从下列代码里选一个：\n" + _TYPES_BRIEF + "\n"
    "方向 d：+1 利好 / -1 利空 / 0 无关或无法判断。强度 s：0～1，"
    "重大（退市、立案、重组、业绩大幅预增/预亏、大额订单）≥0.8，一般 0.4～0.7，轻微 0.2～0.3。\n"
    "只输出 JSON 数组，不要任何文字说明，每项格式：{\"i\":序号,\"t\":\"代码\",\"d\":0,\"s\":0.0}；"
    "序号必须与输入一致，逐条输出，不要遗漏。"
)


def _parse(content, n):
    """尽量稳地把模型输出解析成 {i: (type, polarity, strength)}。"""
    out = {}
    if not content:
        return out
    txt = content.strip()
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.S)
    obj = None
    try:
        obj = json.loads(txt)
    except Exception:  # noqa: BLE001
        m = re.search(r"\[.*\]", txt, re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
            except Exception:  # noqa: BLE001
                obj = None
    if obj is None:
        # 退化：逐行 JSON
        obj = []
        for line in txt.splitlines():
            m = re.search(r"\{.*\}", line)
            if m:
                try:
                    obj.append(json.loads(m.group(0)))
                except Exception:  # noqa: BLE001
                    pass
    if isinstance(obj, dict):
        obj = obj.get("items") or obj.get("data") or []
    if not isinstance(obj, list):
        return out
    for it in obj:
        if not isinstance(it, dict):
            continue
        try:
            i = int(it.get("i"))
            t = str(it.get("t") or "").strip()
            d = int(it.get("d") or 0)
            s = float(it.get("s") or 0.0)
        except Exception:  # noqa: BLE001
            continue
        if 0 <= i < n and t in TYPE_META and d in (-1, 0, 1):
            out[i] = (t, d, max(0.0, min(1.0, s)))
    return out


def classify_batch(cfg, items):
    """items: [{"symbol","name","title","kind"}]，返回同长度列表，每项 None 或 (type,d,s)。"""
    if not items:
        return [], None
    lines = []
    for k, it in enumerate(items):
        kind = "公告" if it.get("kind") == "ann" else "资讯"
        lines.append(f"{k}. [{kind}] {it['name']}｜{it['title'][:110]}")
    user = "\n".join(lines)
    content, err = _chat(cfg, [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}])
    if content is None:
        return [None] * len(items), err
    parsed = _parse(content, len(items))
    res = []
    for k in range(len(items)):
        v = parsed.get(k)
        if v is None or v[1] == 0:
            res.append(None)
        else:
            res.append(v)
    return res, None


def classify_items(items, workers=4):
    """批量语义打分。items: [{"symbol","name","title","kind","article_code","published","url","source"}]。
    返回 (events, stats)。events 结构与 extract.classify_article 一致（带 engine='llm'）。
    失败时返回 ([], stats) —— 调用方回退词典规则。"""
    cfg = load_env()
    stats = {"used": False, "items": len(items), "llm_hit": 0, "calls": 0, "failed": 0, "prompt_tokens": 0,
             "completion_tokens": 0, "err": ""}
    if not cfg or not items:
        stats["err"] = "no_config"
        return [], stats
    stats["used"] = True

    batches = [items[i:i + BATCH] for i in range(0, len(items), BATCH)]

    def job(batch):
        res, err = classify_batch(cfg, batch)
        return batch, res, err

    from concurrent.futures import ThreadPoolExecutor
    events = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for batch, res, err in ex.map(job, batches):
            stats["calls"] += 1
            if err:
                stats["failed"] += 1
                stats["err"] = err
                continue
            for it, v in zip(batch, res):
                if not v:
                    continue
                t, d, s = v
                if d == 0:
                    continue
                if it.get("kind") != "ann" and t not in extract.CORE_NEWS_TYPES:
                    continue
                base_p, base_w, label = TYPE_META[t]
                # 方向以模型判断为准；强度映射到权重：0.5 + 0.5*s 落在 [0.5, 1.0]，乘法语种折扣
                mult = 1.0 if it.get("kind") == "ann" else 0.85
                w = round((0.5 + 0.5 * s) * mult, 3)
                events.append({
                    "type": t, "polarity": 1 if d > 0 else -1, "weight": w, "label": label,
                    "symbol": it["symbol"], "date": it["published"][:10], "published": it["published"],
                    "title": it["title"], "url": it.get("url", ""), "source": it.get("source", "news"),
                    "article_code": it["article_code"], "engine": "llm",
                })
                stats["llm_hit"] += 1
    return events, stats
