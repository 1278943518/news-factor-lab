import json
import time
import urllib.request
import urllib.parse

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Referer": "https://data.eastmoney.com/",
    "Accept": "*/*",
}


def http_get(url, timeout=12, retries=3, backoff=0.8, encoding="utf-8"):
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode(encoding, "replace")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(backoff * (attempt + 1))
    raise RuntimeError(f"GET failed after {retries}: {type(last).__name__}: {last} :: {url[:120]}")


def get_json(url, **kw):
    return json.loads(http_get(url, **kw))


def get_jsonp(url, callback="cb", **kw):
    text = http_get(url, **kw).strip()
    start = text.find("(")
    end = text.rfind(")")
    if start < 0 or end < 0:
        raise ValueError("bad jsonp: " + text[:80])
    body = text[start + 1:end]
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        # 东财 jsonp 里偶有未转义控制字符
        return json.loads(body, strict=False)


def q(params):
    return urllib.parse.urlencode(params)
