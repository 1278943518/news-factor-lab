import html
import json
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import config as C
from .net import get_json, get_jsonp, http_get

TAG = re.compile(r"<[^>]+>")


def clean(text):
    if not text:
        return ""
    text = TAG.sub("", str(text))
    text = html.unescape(text).replace("\u3000", " ").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def tsym(code):
    return ("sh" if code[0] in "69" else "sz") + code


def clean_name(name):
    """去掉除权除息/新股前缀，保证展示名与新闻检索关键词正确。"""
    n = clean(name)
    for p in ("XD", "XR", "DR"):
        if n.startswith(p) and len(n) > 2:
            return n[2:]
    if len(n) > 2 and n[0] in ("N", "C") and "\u4e00" <= n[1] <= "\u9fff":
        return n[1:]
    return n


def _num(v):
    if v is None or v == "-" or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 股票池与快照
# 主源：东财 clist（带行业字段）；备源：新浪沪深300 成分（无行业，用本地缓存补）
SINA_HS300 = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
              "Market_Center.getHQNodeData?page={page}&num=100&sort=symbol&asc=1&node=hs300")


IND_FILE = C.DATA / "industry_map.json"


def _industry_cache():
    if IND_FILE.exists():
        try:
            return json.loads(IND_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
    return {}


def build_industry_sina():
    """用新浪行业分类（49 个行业）构建 代码→行业 映射，缓存到 data/industry_map.json。"""
    raw = http_get("https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php",
                   encoding="gbk", timeout=15, retries=2)
    body = raw[raw.index("{"):raw.rindex("}") + 1]
    nodes = json.loads(body)
    mapping = {}
    for key, val in nodes.items():
        parts = str(val).split(",")
        if len(parts) < 2:
            continue
        ind_name = parts[1].strip()
        for page in (1, 2, 3, 4):
            url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                   f"Market_Center.getHQNodeData?page={page}&num=100&sort=symbol&asc=1&node={key}")
            try:
                d = get_json(url, timeout=10, retries=1)
            except Exception:  # noqa: BLE001
                break
            if not isinstance(d, list) or not d:
                break
            for x in d:
                code = str(x.get("code") or "").strip()
                if code.isdigit():
                    mapping[code] = ind_name
            if len(d) < 100:
                break
    if len(mapping) > 500:
        C.DATA.mkdir(parents=True, exist_ok=True)
        IND_FILE.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    return mapping


def _industry_map():
    ind = _industry_cache()
    if len(ind) < 500:
        try:
            ind = build_industry_sina()
        except Exception:  # noqa: BLE001
            ind = ind or {}
    return ind


def fetch_universe_em():
    base = "https://push2.eastmoney.com/api/qt/clist/get"
    fields = "f2,f3,f5,f6,f8,f9,f12,f14,f20,f21,f23,f62,f100"
    out, pn = [], 1
    while True:
        url = base + "?" + urllib.parse.urlencode({
            "pn": pn, "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2, "fid": "f3",
            "fs": C.UNIVERSE_FS, "fields": fields,
        })
        d = get_json(url, retries=2, timeout=8)
        diff = (d.get("data") or {}).get("diff") or []
        if not diff:
            break
        out.extend(diff)
        total = (d.get("data") or {}).get("total") or 0
        if len(out) >= total:
            break
        pn += 1
    rows = []
    for x in out:
        code = str(x.get("f12") or "").strip()
        if not code or not code.isdigit():
            continue
        rows.append({
            "symbol": code,
            "tsymbol": tsym(code),
            "name": clean_name(x.get("f14")),
            "raw_name": clean(x.get("f14")),
            "price": _num(x.get("f2")),
            "pct": _num(x.get("f3")),
            "volume": _num(x.get("f5")),
            "amount": _num(x.get("f6")),
            "turnover": _num(x.get("f8")),
            "pe": _num(x.get("f9")),
            "pb": _num(x.get("f23")),
            "mktcap": _num(x.get("f20")),
            "floatcap": _num(x.get("f21")),
            "mainflow": _num(x.get("f62")),
            "industry": clean(x.get("f100")) or "—",
        })
    if len(rows) < 100:
        raise RuntimeError(f"东财成分数量异常: {len(rows)}")
    # 成功时更新行业缓存
    try:
        old = _industry_cache()
        old.update({r["symbol"]: r["industry"] for r in rows if r["industry"] != "—"})
        (C.DATA / "industry_map.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return rows


def fetch_universe_sina():
    ind = _industry_map()
    rows, seen = [], set()
    for page in (1, 2, 3, 4):
        d = get_json(SINA_HS300.format(page=page), retries=2, timeout=10)
        if not isinstance(d, list) or not d:
            break
        for x in d:
            code = str(x.get("code") or "").strip()
            if not code.isdigit() or code in seen:
                continue
            seen.add(code)
            mk = _num(x.get("mktcap")) or 0.0
            rows.append({
                "symbol": code,
                "tsymbol": tsym(code),
                "name": clean_name(x.get("name")),
                "raw_name": clean(x.get("name")),
                "price": _num(x.get("trade")),
                "pct": _num(x.get("changepercent")),
                "volume": (_num(x.get("volume")) or 0.0) / 100.0,
                "amount": _num(x.get("amount")),
                "turnover": _num(x.get("turnoverratio")),
                "pe": _num(x.get("per")),
                "pb": _num(x.get("pb")),
                "mktcap": mk * 1e4 if mk else None,
                "floatcap": (_num(x.get("nmc")) or 0.0) * 1e4 or None,
                "mainflow": None,
                "industry": ind.get(code, "—"),
            })
        if len(d) < 100:
            break
    if len(rows) < 100:
        raise RuntimeError(f"新浪成分数量异常: {len(rows)}")
    return rows


def _fix_prefixed_names(rows):
    """XD/XR/DR/N/C 前缀会让数据源把名称截断（如 XD贵州茅）。带前缀时优先用本地名称缓存里的全名。"""
    p = C.DATA / "names_cache.json"
    cache = {}
    if p.exists():
        try:
            cache = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cache = {}
    dirty = False
    for r in rows:
        raw = r.pop("raw_name", r["name"])
        prefixed = raw[:2] in ("XD", "XR", "DR") or (len(raw) > 1 and raw[0] in ("N", "C") and "\u4e00" <= raw[1] <= "\u9fff")
        if prefixed:
            if cache.get(r["symbol"]):
                r["name"] = cache[r["symbol"]]
        else:
            if cache.get(r["symbol"]) != raw:
                cache[r["symbol"]] = raw
                dirty = True
            r["name"] = raw
    if dirty:
        try:
            C.DATA.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return rows


def fetch_universe():
    try:
        rows = fetch_universe_em()
    except Exception:  # noqa: BLE001
        rows = fetch_universe_sina()
    return _fix_prefixed_names(rows)


# ---------------------------------------------------------------- 日K（腾讯，前复权；多域名轮询）
KLINE_URLS = [
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={ts},day,,,{n},qfq",
    "https://ifzq.gtimg.cn/appstock/app/fqkline/get?param={ts},day,,,{n},qfq",
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={ts},day,,,{n},qfq",
]


def fetch_kline(tsymbol, bars=C.KLINE_BARS):
    last = None
    for tpl in KLINE_URLS:
        try:
            d = get_json(tpl.format(ts=tsymbol, n=bars), retries=1, timeout=10)
        except Exception as e:  # noqa: BLE001
            last = e
            continue
        node = ((d.get("data") or {}).get(tsymbol)) or {}
        rows = node.get("qfqday") or node.get("day") or []
        out = []
        for r in rows:
            if not isinstance(r, list) or len(r) < 6:
                continue
            try:
                out.append({
                    "date": str(r[0])[:10],
                    "open": float(r[1]),
                    "close": float(r[2]),
                    "high": float(r[3]),
                    "low": float(r[4]),
                    "vol": float(r[5]),
                })
            except (TypeError, ValueError):
                continue
        if out:
            return out
    raise RuntimeError(f"K线全部域名失败: {type(last).__name__ if last else 'empty'}: {last}")


def fetch_index_sina(bars=C.KLINE_BARS):
    """兜底：新浪指数日K（指数无复权问题）。"""
    url = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           f"CN_MarketData.getKLineData?symbol={C.INDEX_SYMBOL}&scale=240&ma=no&datalen={bars}")
    d = get_json(url)
    out = []
    for r in d or []:
        try:
            out.append({"date": str(r["day"])[:10], "open": float(r["open"]), "close": float(r["close"]),
                        "high": float(r["high"]), "low": float(r["low"]), "vol": float(r["volume"])})
        except (KeyError, TypeError, ValueError):
            continue
    return out


# ---------------------------------------------------------------- 个股新闻（东财搜索）
NEWS_API = "https://search-api-web.eastmoney.com/search/jsonp"


def fetch_news(symbol, name, page_size=C.NEWS_PAGE_SIZE):
    param = {
        "uid": "", "keyword": name, "type": ["cmsArticleWebOld"],
        "client": "web", "clientType": "web", "clientVersion": "curr",
        "param": {"cmsArticleWebOld": {
            "searchScope": "default", "sort": "default",
            "pageIndex": 1, "pageSize": page_size, "preTag": "", "postTag": "",
        }},
    }
    url = NEWS_API + "?cb=cb&param=" + urllib.parse.quote(json.dumps(param, ensure_ascii=False))
    d = get_jsonp(url)
    rows = ((d.get("result") or {}).get("cmsArticleWebOld")) or []
    out = []
    for a in rows:
        code = str(a.get("code") or "").strip()
        title = clean(a.get("title"))
        published = str(a.get("date") or "").strip()
        if not code or not title or not published:
            continue
        link = a.get("url") or f"https://finance.eastmoney.com/a/{code}.html"
        out.append({
            "article_code": code,
            "symbol": symbol,
            "published": published,
            "title": title,
            "content": clean(a.get("content"))[:220],
            "url": link,
            "media": clean(a.get("mediaName")) or "东财资讯",
            "source": "news",
        })
    return out


# ---------------------------------------------------------------- 个股公告（东财）
ANN_API = "https://np-anotice-stock.eastmoney.com/api/security/ann"


def fetch_announcements(symbol, page_size=C.ANN_PAGE_SIZE):
    url = ANN_API + "?" + urllib.parse.urlencode({
        "sr": -1, "page_size": page_size, "page_index": 1, "ann_type": "A",
        "client_source": "web", "stock_list": symbol,
    })
    d = get_json(url)
    rows = ((d.get("data") or {}).get("list")) or []
    out = []
    for a in rows:
        art = str(a.get("art_code") or "").strip()
        title = clean(a.get("title"))
        date = str(a.get("notice_date") or "")[:10]
        if not art or not title or not date:
            continue
        # display_time 若带真实时分则采用，否则记为盘前 08:00
        disp = str(a.get("display_time") or "")
        m = re.search(r"(\d{2}:\d{2}:\d{2})", disp)
        published = f"{date} {m.group(1) if m else '08:00:00'}"
        out.append({
            "article_code": art,
            "symbol": symbol,
            "published": published,
            "title": title,
            "content": "",
            "url": f"https://data.eastmoney.com/notices/detail/{symbol}/{art}.html",
            "media": "公司公告",
            "source": "ann",
        })
    return out


# ---------------------------------------------------------------- 并发抓取单只股票
def fetch_one(row):
    sym, ts, name = row["symbol"], row["tsymbol"], row["name"]
    res = {"symbol": sym, "ok": {}, "err": {}}
    try:
        res["kline"] = fetch_kline(ts)
        res["ok"]["kline"] = len(res["kline"])
    except Exception as e:  # noqa: BLE001
        res["err"]["kline"] = f"{type(e).__name__}: {e}"[:160]
    try:
        res["news"] = fetch_news(sym, name)
        res["ok"]["news"] = len(res["news"])
    except Exception as e:  # noqa: BLE001
        res["err"]["news"] = f"{type(e).__name__}: {e}"[:160]
    try:
        res["ann"] = fetch_announcements(sym)
        res["ok"]["ann"] = len(res["ann"])
    except Exception as e:  # noqa: BLE001
        res["err"]["ann"] = f"{type(e).__name__}: {e}"[:160]
    return res


def fetch_all(rows, workers=C.MAX_WORKERS, log=print):
    results, failed = {}, 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fetch_one, r): r for r in rows}
        for i, fut in enumerate(as_completed(futs), 1):
            r = futs[fut]
            try:
                out = fut.result()
                results[r["symbol"]] = out
                if out["err"]:
                    failed += 1
                    log(f"  [warn] {r['symbol']} {r['name']} 部分失败: {out['err']}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                log(f"  [err] {r['symbol']} {r['name']} {type(e).__name__}: {e}")
            if i % 50 == 0 or i == len(rows):
                log(f"  抓取进度 {i}/{len(rows)}")
    return results, failed


def fetch_index():
    try:
        bars = fetch_kline(C.INDEX_SYMBOL)
    except Exception:  # noqa: BLE001
        bars = fetch_index_sina()
    if not bars:
        raise RuntimeError("指数K线为空: " + C.INDEX_SYMBOL)
    return bars
