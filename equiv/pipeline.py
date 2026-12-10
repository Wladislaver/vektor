"""Deep-Research-style pipeline: requirements = sub-tasks, pages from whitelisted sources,
LLM extracts value + quote, code verifies the quote and compares. Second pass for gaps."""
import re
from concurrent.futures import ThreadPoolExecutor
from . import search, llm, compare, config, gisp


def _norm(s):
    return re.sub(r"[\s *|_`#]+", " ", str(s).lower().replace("ё", "е")).strip()


def quote_ok(quote, text):
    q = _norm(quote)
    return len(q) >= 3 and q in _norm(text)


def is_russian(model):
    m = model.lower()
    return any(b in m for b in config.RU_BRANDS)


SALT = __import__("os").environ.get("LLM_CACHE_SALT", "")  # bench: fresh LLM calls for honest timing
OKPD2 = ""  # product class of the current job (from KTRU), set by main before a run

BATCH = int(__import__('os').environ.get('LLM_BATCH', '12'))

EXTRA = [{"id": "x_maker", "name": "Производитель (компания-изготовитель)", "op": "info", "values": [], "unit": ""},
         {"id": "x_country", "name": "Страна производства (происхождения)", "op": "info", "values": [], "unit": ""}]


def _same_model(model, text):
    """Every model-code token (with a digit) must be in the url/title: M1121nw is not P1121nw."""
    lat = str.maketrans("авекмнорстх", "abekmhopctx")
    t = re.sub(r"[-_\s]", "", text.lower().translate(lat))
    toks = [re.sub(r"[-_]", "", x.lower().translate(lat)) for x in re.findall(r"[A-Za-zА-Яа-я0-9\-]+", model) if re.search(r"\d", x)]
    return bool(toks) and all(k in t for k in toks)


def check_model(model, requirements, log=None, max_pages=3):
    log = log if log is not None else []
    if llm.CANCEL.is_set():  # cached runs make no LLM calls, so check cancel here too
        raise llm.Cancelled()
    requirements_all = list(requirements) + EXTRA
    pages = search.find_pages(model, max_pages=max_pages + 3)
    log.append(f"{model}: найдено страниц в белом списке: {len(pages)}")
    found = {}  # req_id -> spec (best rank first)
    conflicts = {}
    used = 0  # count only pages that gave values: a blocked/JS vendor page must not eat the shop's slot
    for p in pages:
        if used >= max_pages:
            break
        todo = [r for r in requirements_all if r["id"] not in found]
        if not todo:
            break
        page = search.fetch(p["url"])
        if not page["text"]:
            log.append(f"  {p['url']}: не скачалась")
            continue
        chunk = search.chunk_for_specs(page["text"])
        ck = f"x4{SALT}{llm.TAG}:{model}:{p['url']}:" + ",".join(r["id"] for r in todo)
        specs = search.cache_get(ck)
        if specs is None:
            batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
            with ThreadPoolExecutor(max_workers=5) as ex:
                parts = list(ex.map(lambda b: llm.extract_specs(model, b, chunk), batches))
            specs = [x for p_ in parts for x in p_]
            search.cache_put(ck, specs)
        good = 0
        for s in specs:
            rid = s.get("id")
            if rid not in {r["id"] for r in todo}:
                continue
            if not quote_ok(s.get("quote", ""), page["text"]):
                continue  # no quote in page text = no value
            if compare.wrong_mapping(next(r["name"] for r in todo if r["id"] == rid), s.get("quote", "")):
                continue  # quote is about another function (print vs scan, RAM vs storage)
            spec = {"value": s.get("value", ""), "quote": s.get("quote", ""), "url": p["url"],
                    "label": p["label"], "rank": p["rank"], "fetched": page["fetched"]}
            found[rid] = spec
            good += 1
        used += 1 if good else 0
        log.append(f"  {p['label']} {p['url']}: подтверждено цитатами {good}")
    # second pass: shops rarely list the delivery set; ask the manufacturer's site for whatever is still missing
    gap = [r for r in requirements if r["id"] not in found]
    if gap:
        seen = {p["url"] for p in pages[:max_pages]}
        extra = [x for x in search.web_search(f"{model} комплект поставки", limit=10)
                 if x.get("url") and x["url"] not in seen and (search.source_rank(x["url"])[0] == 1 or search.is_maker_url(x["url"], model.split()[0]))
                 and _same_model(model, x["url"] + " " + x.get("title", ""))]
        # datasheets (PDF) linked from the manufacturer's pages: specs are often only there
        for p_ in [p_ for p_ in pages[:max_pages] if p_["rank"] == 1][:1]:
            for u in search.doc_links(p_["url"]):
                if u not in seen and _same_model(model, u + " " + p_["url"]):
                    extra.append({"url": u, "title": "PDF"})
        for x in extra[:2]:
            page = search.fetch(x["url"])
            if not page["text"]:
                continue
            chunk = search.chunk_for_specs(page["text"], kws=("Комплект поставки", "комплект поставки", "Комплектация", "Характеристики"))
            ck = f"x4{SALT}{llm.TAG}:{model}:{x['url']}:" + ",".join(r["id"] for r in gap)
            specs = search.cache_get(ck)
            if specs is None:
                batches = [gap[i:i + BATCH] for i in range(0, len(gap), BATCH)]
                with ThreadPoolExecutor(max_workers=5) as ex:
                    parts = list(ex.map(lambda b: llm.extract_specs(model, b, chunk), batches))
                specs = [y for p_ in parts for y in p_]
                search.cache_put(ck, specs)
            good = 0
            for s_ in specs:
                if s_.get("id") in {r["id"] for r in gap} and s_.get("id") not in found and quote_ok(s_.get("quote", ""), page["text"]) \
                        and not compare.wrong_mapping(next(r["name"] for r in gap if r["id"] == s_["id"]), s_.get("quote", "")):
                    found[s_["id"]] = {"value": s_.get("value", ""), "quote": s_.get("quote", ""), "url": x["url"],
                                       "label": "производитель", "rank": 1, "fetched": page["fetched"]}
                    good += 1
            gap = [r for r in gap if r["id"] not in found]
            pages = pages + [{"url": x["url"], "rank": 1, "label": "производитель", "title": x.get("title", "")}]
            if not gap:
                break
            log.append(f"  второй заход, производитель {x['url']}: добавлено {good}")
    verdicts = [compare.compare(r, found.get(r["id"])) for r in requirements]
    # critic pass (as in PaperBanana): every "fail" is re-checked against its quote; a wrong mapping is not evidence
    fails = [(i, v) for i, v in enumerate(verdicts) if v["status"] == "fail"]
    if fails:
        def _crit(iv):
            i, v = iv
            ck = f"c2{SALT}{llm.TAG}:{v['name']}:{v.get('found')}:{v.get('quote')}"
            res = search.cache_get(ck)
            if res is None:
                res = list(llm.critic(v["name"], v.get("found", ""), v.get("quote", "")))
                search.cache_put(ck, res)
            return i, res
        with ThreadPoolExecutor(max_workers=5) as ex:
            for i, (about, val) in ex.map(_crit, fails):
                if not about:
                    v = verdicts[i]
                    verdicts[i] = {**v, "status": "no_data", "reason": f"источник неоднозначен («{v.get('quote','')}»), запросить у поставщика"}
                    log.append(f"  критик снял несоответствие: {v['name'][:50]}")
    maker = found.get("x_maker", {}).get("value", "")
    country = found.get("x_country", {}).get("value", "")
    reg = gisp.lookup(model, OKPD2)
    if reg:
        russian, ru_source = True, "реестр Минпромторга (ГИСП): " + reg
    elif gisp.available():
        russian, ru_source = False, "нет в выгрузке реестра ГИСП"
    else:
        russian = is_russian(model) or is_russian(maker) or ("росси" in country.lower())
        ru_source = "по бренду/странице, сверить номер в реестре ГИСП" if russian else ""
    return {"model": model, "russian": russian, "ru_source": ru_source, "manufacturer": maker, "country": country, "pages": pages, "verdicts": verdicts,
            "summary": compare.summarize(verdicts)}


def check_models(models, requirements):
    log = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        res = list(ex.map(lambda m: check_model(m, requirements, log), models))
    return res, log


def brand(model):
    return model.split()[0].lower() if model.split() else model.lower()


RU_MAKERS = ["Катюша", "Булат", "Rikor", "Аквариус", "Рикор"]


def _key_phrase(requirements):
    """Short search phrase from the most selective requirements (numbers with units, key enums)."""
    parts = []
    for r in requirements:
        v = " ".join(r["values"])
        if r["op"] == "eq" and len(v) < 25:
            parts.append(v)
        elif r["op"] == "=" and len(v) < 12:  # exact numbers like diagonal 27 must steer the search
            parts.append(f"{v}{r.get('unit') or ''}" if r.get("unit") else v)
        elif r["op"] in (">=", "<=") and "скорость" in r["name"].lower():
            parts.append(f"{v} стр/мин")
    return " ".join(dict.fromkeys(parts))[:90]


def _norm_model(m):
    return re.sub(r"[^a-zа-я0-9]", "", m.lower())


def discover_candidates(product, requirements, n=8, log=None):
    """Candidates from real search results (shops/manufacturers in the whitelist), not from LLM memory.
    A model name is kept only if its model code literally occurs in some title."""
    log = log if log is not None else []
    kp = _key_phrase(requirements)
    queries = [f"{product} {kp} купить", f"{product} {kp} характеристики"] + [f"{b} {product} {kp}" for b in RU_MAKERS[:2]]
    titles = []
    for q in queries:
        for x in search.web_search(q, limit=10):
            if search.source_rank(x.get("url") or "")[0] is not None and x.get("title"):
                titles.append(x["title"])
    titles = list(dict.fromkeys(titles))
    log.append(f"Поиск кандидатов: {len(queries)} запроса, заголовков из белого списка: {len(titles)}")
    names = llm.models_from_titles(product, titles) if titles else []
    blob = _norm_model(" ".join(titles))
    out = []
    for m in names:
        code = [t for t in m.split() if any(ch.isdigit() for ch in t)]
        if code and all(_norm_model(c) in blob for c in code) and _norm_model(m) not in [_norm_model(o) for o in out]:
            out.append(m)
    ru = [m for m in out if is_russian(m)]
    rest = [m for m in out if not is_russian(m)]
    return (ru + rest)[:n]


def find_suitable(product, requirements, n_candidates=8, extra=None):
    log0 = []
    cands = discover_candidates(product, requirements, n=n_candidates, log=log0)
    if len(cands) < 4:  # fallback: LLM memory, checked like everything else
        cands = list(dict.fromkeys(cands + llm.propose_candidates(product, requirements, n=n_candidates - len(cands))))
    if extra:
        cands = list(dict.fromkeys(extra + cands))
    results, log = check_models(cands, requirements)
    log = log0 + [f"Кандидаты: {', '.join(cands)}"] + log
    # suitable = no mismatches AND at least 40% of rows confirmed by quotes (no sources = no evidence)
    core = [q for q in requirements if not compare.is_supply(q)]
    ok = [r for r in results if r["summary"]["fail"] == 0 and r["summary"]["ok"] >= 0.4 * len(core)]
    # pick distinct manufacturers
    picked, brands = [], set()
    for r in sorted(ok, key=lambda r: (not r["russian"], r["summary"]["no_data"])):
        if brand(r["model"]) not in brands:
            picked.append(r)
            brands.add(brand(r["model"]))
    near = sorted([r for r in results if r not in ok], key=lambda r: (r["summary"]["fail"], r["summary"]["no_data"]))
    # which requirement cuts most candidates
    cut = {}
    for r in results:
        for v in r["verdicts"]:
            if v["status"] == "fail":
                cut.setdefault(v["req_id"], {"name": v["name"], "required": v["required"], "models": []})["models"].append(
                    f"{r['model']}: {v.get('found','')}")
    blockers = sorted(cut.values(), key=lambda x: -len(x["models"]))[:3]
    enough = len(picked) >= 2 and any(r["russian"] for r in picked)
    return {"candidates": cands, "results": results, "picked": picked[:3], "near": near[:5],
            "blockers": blockers, "enough": enough, "log": log}
