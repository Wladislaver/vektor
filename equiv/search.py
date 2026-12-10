"""Search model pages on whitelisted sources and fetch their text. Everything is cached in SQLite
so the demo works without network."""
import json
import os
import re
import sqlite3
import time
from urllib.parse import urlparse
import httpx
from . import config

DB = config.DATA / "cache.sqlite"


def _db():
    c = sqlite3.connect(DB)
    c.execute("create table if not exists kv(k text primary key, v text, ts real)")
    return c


def cache_get(k):
    with _db() as c:
        r = c.execute("select v from kv where k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else None


def cache_put(k, v):
    with _db() as c:
        c.execute("insert or replace into kv values(?,?,?)", (k, json.dumps(v, ensure_ascii=False), time.time()))


def source_rank(url):
    host = urlparse(url).netloc.lower()
    if any(b in host for b in config.BANNED):
        return None, None
    for dom, rank, label in config.SOURCES:
        if dom in host:
            return rank, label
    if url.lower().endswith(".pdf"):
        return 2, "PDF-паспорт"
    return None, None


def _fc_headers():
    return {"Authorization": "Bearer " + config.FIRECRAWL_API_KEY}


def web_search(query, limit=8):
    k = "s:" + query
    hit = cache_get(k)
    if hit is not None:
        return hit
    res = []
    if config.SEARCH_BACKEND == "yandex":
        res = _yandex_search(query, limit)
    elif config.SEARCH_BACKEND == "searxng":
        res = _searxng(query, limit)
    else:
        with httpx.Client(timeout=60) as c:
            r = c.post("https://api.firecrawl.dev/v2/search", headers=_fc_headers(), json={"query": query, "limit": limit})
            if r.status_code == 200:
                for x in r.json().get("data", {}).get("web", []):
                    res.append({"url": x.get("url"), "title": x.get("title", "")})
    if res and _on_topic(query, res):  # never cache empty or junk answers (a half-banned engine returns random pages)
        cache_put(k, res)
    return res


_STOP = {"характеристики", "технические", "купить", "комплект", "поставки", "официальный", "сайт", "производителя"}


def _on_topic(query, res):
    q = re.sub(r"site:\S+|\bOR\b", " ", query).lower()
    words = [w for w in re.findall(r"[a-zа-я0-9]+", q) if len(w) > 3 and w not in _STOP]
    hay = " ".join((x.get("url", "") + " " + x.get("title", "")).lower() for x in res)
    return not words or any(w in hay for w in words)


PRIMARY = "startpage,yahoo,bing,presearch,ask,mojeek"  # brave/duckduckgo banned 10.12
BACKUP = "google vps,presearch vps,bing vps"  # through the Hetzner VPS (ssh SOCKS), for when the home IP is banned


def _norm(t):
    return re.sub(r"[^a-zа-я0-9]", "", (t or "").lower())


def _relevant(query, res):
    """Drop junk: a degraded engine (bing 10.12) answers "D-Link DGS-1510-28XMP" with pages about the letter D.
    Keep results that mention a model token with a digit (DGS-1510-28XMP, M3040dnwia); no such token: keep all."""
    q = re.sub(r"site:\S+|\bOR\b|[()]", " ", query)
    toks = [_norm(t) for t in re.findall(r"[A-Za-zА-Яа-я0-9\-_/.]+", q) if re.search(r"\d", t) and len(_norm(t)) >= 3]
    if not toks:
        return res
    return [x for x in res if any(t in _norm(x.get("url", "") + " " + x.get("title", "") + " " + x.get("content", "")) for t in toks)]


def _searxng(query, limit):
    """Self-hosted SearXNG metasearch on V100 (docker 'searxng', 127.0.0.1:8888): free, no API keys.
    Home IP first; if it returns almost nothing relevant (engines banned or degraded), repeat through the VPS exit."""
    res = _relevant(query, _searxng_once(query, limit, PRIMARY))
    if len(res) < 3:
        have = {r["url"] for r in res}
        res = res + [x for x in _relevant(query, _searxng_once(query, limit, BACKUP)) if x["url"] not in have]
    return res


def _searxng_once(query, limit, engines):
    try:
        with httpx.Client(trust_env=False, timeout=30) as c:
            # explicit engine list: without it SearXNG returns nothing once one engine (duckduckgo) hits a CAPTCHA
            r = c.get("http://127.0.0.1:8888/search", params={"q": query, "format": "json", "language": "ru",
                                                              "engines": engines})
        r.raise_for_status()
        return [{"url": x.get("url"), "title": x.get("title", ""), "content": x.get("content", "")} for x in r.json().get("results", [])][:limit * 2]
    except Exception:
        return []


def _yandex_search(query, limit):
    body = {"query": {"searchType": "SEARCH_TYPE_RU", "queryText": query}, "folderId": config.YANDEX_FOLDER_ID,
            "responseFormat": "FORMAT_XML", "groupSpec": {"groupsOnPage": str(limit)}}
    with httpx.Client(trust_env=False, timeout=60) as c:
        r = c.post("https://searchapi.api.cloud.yandex.net/v2/web/search",
                   headers={"Authorization": f"Api-Key {config.YANDEX_API_KEY}"}, json=body)
        r.raise_for_status()
        import base64
        xml = base64.b64decode(r.json()["rawData"]).decode("utf-8", "ignore")
        urls = re.findall(r"<url>(.*?)</url>", xml)
        return [{"url": u, "title": ""} for u in urls[:limit]]


UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")


def _fetch_direct(url, proxy=None):
    """Download the page from V100 itself (Russian sites directly, no proxy) and extract text with tables."""
    try:
        with httpx.Client(trust_env=False, timeout=40, follow_redirects=True, proxy=proxy,
                          headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"}) as c:
            r = c.get(url)
        if r.status_code != 200:
            return ""
        ct = r.headers.get("content-type", "")
        if "pdf" in ct or url.lower().split("?")[0].endswith(".pdf"):
            import fitz
            doc = fitz.open(stream=r.content, filetype="pdf")
            return "\n".join(p.get_text() for p in doc)[:200000]
        import trafilatura
        txt = trafilatura.extract(r.text, include_tables=True, include_links=False, output_format="markdown",
                                  favor_recall=True) or ""
        if len(txt) < 500:  # spec tables often live outside the "main content": take all visible text
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(r.text, "lxml")
            for t in soup(["script", "style", "noscript", "svg"]):
                t.decompose()
            txt = re.sub(r"\n\s*\n+", "\n", soup.get_text("\n"))
        return txt
    except Exception:
        return ""


BOT_WORDS = ("не роботом", "не ботом", "проверку", "доступ к сайту", "403 error", "captcha", "access denied")
_BSEM = __import__("threading").BoundedSemaphore(2)


def _bad(text):
    t = (text or "").lower()
    return len(t) < 800 or (len(t) < 3000 and any(w in t for w in BOT_WORDS))


def _fetch_browser(url):
    """Headless Chromium for JS / soft anti-bot shops (system python has Playwright)."""
    import subprocess
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("https_proxy", "http_proxy", "all_proxy")}
    with _BSEM:
        try:
            r = subprocess.run(["/usr/bin/python3", str(config.ROOT / "tools" / "browser_fetch.py"), url],
                               capture_output=True, text=True, timeout=60, env=env)
            return r.stdout
        except Exception:
            return ""


def fetch(url):
    k = "p:" + url
    hit = cache_get(k)
    if hit is not None:
        return hit
    text = _fetch_direct(url)
    if "citilink.ru/product/" in url and "/properties" not in url:
        # citilink keeps the spec table on a separate tab: glue it to the product page
        text = (_fetch_direct(url.split("?")[0].rstrip("/") + "/properties/") + "\n" + (text or "")).strip()
    if _bad(text):
        text = _fetch_browser(url)
    if _bad(text):  # foreign vendor sites (palit.com etc.) often answer only via the foreign exit
        text = _fetch_direct(url, proxy="http://127.0.0.1:18080")
    if _bad(text):
        text = ""
    if not text and os.environ.get("FETCH_FALLBACK") == "firecrawl":
        with httpx.Client(timeout=90) as c:
            r = c.post("https://api.firecrawl.dev/v2/scrape", headers=_fc_headers(),
                       json={"url": url, "formats": ["markdown"], "onlyMainContent": True})
            if r.status_code == 200:
                text = r.json().get("data", {}).get("markdown", "") or ""
    page = {"url": url, "text": text, "fetched": time.strftime("%d.%m.%Y")}
    if text:
        cache_put(k, page)
    return page


def find_pages(model, max_pages=4):
    """Pages about one model: manufacturer first, then shops. Only whitelisted domains."""
    brand_ = model.split()[0] if model.split() else model
    md = maker_domain(brand_)
    # site-restricted shop query first: plain queries often return only the brand homepage and wiki (10.12, RTX 5060)
    shops = " OR ".join(f"site:{d}" for d in ("citilink.ru", "regard.ru", "nix.ru", "kns.ru"))
    queries = ([f"{model} {md}"] if md else []) + [f"{model} ({shops})", f"{model} характеристики"]
    seen, pages = set(), []
    for q in queries:
        for x in web_search(q, limit=10):
            u = x["url"]
            if not u or u in seen:
                continue
            seen.add(u)
            rank, label = source_rank(u)
            if md and urlparse(u).netloc.lower().endswith(md):
                rank, label = 1, "производитель"  # official site found by search, for any brand
            if rank is None:
                continue
            pages.append({"url": u, "rank": rank, "label": label, "title": x.get("title", "")})
        if len([p for p in pages if p["rank"] == 1]) >= 1 and len(pages) >= max_pages:
            break
    # model name must appear in the title/url, otherwise it is another model
    toks = [t.lower() for t in re.findall(r"[A-Za-zА-Яа-я0-9\-]+", model) if re.search(r"\d", t)]
    def relevant(p):
        s = (p["url"] + " " + p["title"]).lower().replace("-", "").replace("_", "")
        return not toks or any(t.replace("-", "") in s for t in toks)
    pages = [p for p in pages if relevant(p)]
    pages.sort(key=lambda p: p["rank"])
    return pages[:max_pages]


def chunk_for_specs(text, limit=14000, kws=("Характеристики", "характеристики", "Технические", "Спецификац")):
    """Give the model the specs block, not the whole page."""
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)  # images
    t = re.sub(r"\]\([^)]*\)", "]", t)  # link targets
    t = re.sub(r"\n{3,}", "\n\n", t)
    i = -1
    for kw in kws:
        i = t.find(kw)
        if i >= 0:
            break
    if i < 0 or len(t) <= limit:
        return t[:limit]
    return t[max(0, i - 500): i - 500 + limit]


# ---------------------------------------------------------------- manufacturer site + datasheets (any product)

_TR = str.maketrans({"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
                     "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
                     "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ы": "y", "э": "e",
                     "ю": "u", "я": "ya", "ь": "", "ъ": ""})


def _brand_keys(brand):
    b = brand.lower().strip("«»\"' ")
    keys = {re.sub(r"[^a-z0-9]", "", b), re.sub(r"[^a-z0-9]", "", b.translate(_TR))}
    return {k for k in keys if len(k) >= 3}


def maker_domain(brand):
    """Official site of a brand, found by search, not by a hand-made list: the first result whose second-level
    domain contains the brand (катюша -> katusha-it.ru, logitech -> logitech.com). Cached."""
    k = "maker:" + brand.lower()
    hit = cache_get(k)
    if hit is not None:
        return hit or None
    keys = _brand_keys(brand)
    dom = ""
    shops = [d for d, rank, _ in config.SOURCES if rank >= 3] + config.BANNED
    for x in web_search(f"{brand} официальный сайт производителя", limit=10):
        host = urlparse(x.get("url") or "").netloc.lower().removeprefix("www.")
        if not host or any(s in host for s in shops):
            continue
        sld = host.split(".")[-2] if host.count(".") >= 1 else host
        if any(key in sld.replace("-", "") for key in keys) and len(sld.replace("-", "")) <= max(map(len, keys)) + 8:
            dom = ".".join(host.split(".")[-2:])
            break
    cache_put(k, dom)
    return dom or None


def is_maker_url(url, brand):
    d = maker_domain(brand)
    return bool(d) and urlparse(url).netloc.lower().endswith(d)


DOC_WORDS = ("datasheet", "spec", "brochure", "leaflet", "буклет", "характерист", "спецификац", "паспорт", "листовк", "catalog")


def doc_links(url, limit=2):
    """PDF datasheets linked from a manufacturer page (specs are often only in the PDF)."""
    k = "pdfs:" + url
    hit = cache_get(k)
    if hit is not None:
        return hit
    out = []
    try:
        from bs4 import BeautifulSoup
        from urllib.parse import urljoin
        with httpx.Client(trust_env=False, timeout=40, follow_redirects=True,
                          headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"}) as c:
            r = c.get(url)
        if r.status_code == 200 and "html" in r.headers.get("content-type", ""):
            for a in BeautifulSoup(r.text, "lxml").find_all("a", href=True):
                h = urljoin(url, a["href"])
                if not h.lower().split("?")[0].endswith(".pdf"):
                    continue
                label = (a.get_text(" ") + " " + h).lower()
                score = sum(w in label for w in DOC_WORDS)
                out.append((score, h))
    except Exception:
        pass
    out = [h for _, h in sorted(set(out), key=lambda x: -x[0])][:limit]
    cache_put(k, out)
    return out
