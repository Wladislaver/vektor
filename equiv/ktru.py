"""Product name and KTRU code suggestions for a ТЗ that lacks them (10.12, Vlad: the user must not need to know KTRU).

Product: the LLM names the item from its requirement list. KTRU: codes are taken only from real web search results
(zakupki.gov.ru and KTRU directories), never invented by the LLM; the LLM only ranks the found codes.
"""
import collections
import json
import re
import sqlite3
import threading
from . import search, llm, config

_DB = config.ROOT / "data" / "ktru.sqlite"
_LOCK = threading.Lock()


def _db():
    c = sqlite3.connect(_DB)
    c.execute("CREATE TABLE IF NOT EXISTS ktru(code TEXT PRIMARY KEY, name TEXT, url TEXT, query TEXT, hits INT DEFAULT 1)")
    return c


def _store(opts, query):
    with _LOCK, _db() as c:
        for o in opts:
            c.execute("INSERT INTO ktru(code,name,url,query) VALUES(?,?,?,?) ON CONFLICT(code) DO UPDATE SET hits=hits+1,"
                      " name=CASE WHEN ktru.name='' THEN excluded.name ELSE ktru.name END",
                      (o["code"], o.get("name", ""), o.get("url", ""), query))


def _stem(w):
    return w[:-2] if len(w) > 5 else w


def local(query, limit=8):
    """Instant lookup in the local KTRU base (filled by earlier searches and the seed list)."""
    words = [_stem(w) for w in re.findall(r"[а-яёa-z0-9]+", query.lower()) if len(w) > 2]
    if not words:
        return []
    with _db() as c:
        rows = c.execute("SELECT code,name,url,query,hits FROM ktru").fetchall()
    scored = []
    for code, name, url, q, hits in rows:
        hay = f"{name} {q}".lower()
        sc = sum(1 for w in words if w in hay)
        if sc:
            in_name = sum(1 for w in words if w in name.lower())
            scored.append((sc, in_name, hits, code, name, url))
    scored.sort(key=lambda x: (-x[0], -x[1], -x[2], x[3]))
    return [{"code": c, "name": n, "url": u, "full": sc == len(words)} for sc, _, _, c, n, u in scored[:limit]]

CODE = re.compile(r"\d{2}\.\d{2}\.\d{2}\.\d{3}-\d{8}")
GENERIC = {"", "товар", "наименование", "без названия"}


def product_name(requirements):
    names = "; ".join(str(r.get("name", "")) for r in requirements[:40])
    out = llm.chat("Ты специалист по госзакупкам. Ответь только названием товара, 2-5 слов, по-русски, без кавычек.",
                   f"Как называется товар для закупки с такими характеристиками: {names}", max_tokens=30)
    out = out.strip().strip("«»\"'.").split("\n")[0]
    return out[:80]


def _label(text, code):
    t = CODE.sub(" ", text)
    t = re.sub(r"(?i)\b(ктру|код|позици[яи]|каталог[а-я]*|товаров, работ, услуг|окпд ?2?|справочник|описание)\b", " ", t)
    t = re.sub(r"[|:\-–—·•]+", " ", t)
    t = re.sub(r"(?i)(tenderguru\.ru|44 ?фз ?\d{4}|44-фз|в разделе [\d.]+|✅|купить|цена)", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" ,.")
    return t[:90]


def ktru_options(product, limit=6, rank=True):
    loc = local(product, limit)
    if sum(1 for o in loc if o["full"]) >= 2:  # every query word matched: trust the local base, no web trip
        return [o for o in loc if o["full"]]
    opts = _web_options(product, rank)
    _store(opts, product)
    return (opts or [o for o in loc if o["full"]])[:limit]


def _web_options(product, rank=True):
    found = collections.OrderedDict()
    hits = collections.Counter()
    for q in (f"КТРУ {product}", f"{product} код КТРУ 44-ФЗ"):
        for x in search.web_search(q, limit=10):
            text = f"{x.get('title', '')} {x.get('content', '')}"
            for code in CODE.findall(text + " " + (x.get("url") or "")):
                hits[code] += 1
                if code not in found or len(found[code]["name"]) < 4:
                    found[code] = {"code": code, "name": _label(x.get("title", "") or text, code), "url": x.get("url")}
    opts = sorted(found.values(), key=lambda o: -hits[o["code"]])[:12]
    if rank and len(opts) > 1:
        try:
            listing = "\n".join(f"{i}. {o['code']} {o['name']}" for i, o in enumerate(opts))
            ans = llm.chat("Ты специалист по госзакупкам 44-ФЗ. Ответь только JSON-массивом номеров.",
                           f"Товар: {product}\nВарианты кодов КТРУ из поиска:\n{listing}\n"
                           "Отсортируй номера от самого подходящего к наименее подходящему, неподходящие (другой товар) не включай.",
                           max_tokens=60)
            order = [int(i) for i in json.loads(re.search(r"\[.*?\]", ans, re.S).group(0)) if 0 <= int(i) < len(opts)]
            if order:
                opts = [opts[i] for i in dict.fromkeys(order)]
        except Exception:
            pass
    return opts[:8]


def suggest(product, requirements):
    p = (product or "").strip()
    auto_product = p.lower() in GENERIC
    if auto_product:
        p = product_name(requirements)
    return {"product": p, "auto_product": auto_product, "ktru": ktru_options(p) if p else []}
