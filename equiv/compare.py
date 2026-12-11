"""Deterministic comparison: requirement + extracted value -> verdict. No LLM here."""
import re

YES = ("да", "есть", "имеется", "поддерживается", "поддержка", "+", "yes", "присутствует", "в комплекте", "входит")
NO = ("нет", "отсутствует", "не поддерживается", "-", "no", "не входит", "не предусмотрен")

ENERGY = ["G", "F", "E", "D", "C", "B", "A", "A+", "A++", "A+++"]

SYN = {
    "электрографическая": ["электрографическ", "лазерн", "светодиодн", "led", "laser", "электрофотограф"],
    "черно-белая": ["черно-бел", "чёрно-бел", "монохром", "mono", "ч/б"],
    "а4": ["a4", "а4"],
    "fullhd": ["1920", "full hd", "fullhd", "fhd", "1080p"],
    "full hd": ["1920", "full hd", "fullhd", "fhd", "1080p"],
    "fhd": ["1920", "full hd", "fullhd", "fhd", "1080p"],
    "4k": ["3840", "4k", "uhd", "2160p"],
    "windows": ["windows", "win"],
    "linux": ["linux", "астра", "astra", "alt", "альт", "ред ос", "red os", "ubuntu"],
    "macos": ["mac os", "macos", "os x", "mac"],
    "ethernet (rj-45)": ["ethernet", "rj-45", "rj45", "lan", "10/100", "1000base", "сетев"],
    "usb": ["usb"],
    "планшетный": ["планшет", "flatbed", "стекло"],
    "протяжный": ["протяж", "автоподатчик", "adf", "дадф", "радф", "dadf", "radf", "автоподач"],
    "на электронную почту": ["e-mail", "email", "электронную почту", "почт", "scan to email"],
    "в сетевую папку": ["сетевую папку", "smb", "ftp", "сетевая папка", "scan to folder", "в папку"],
    "на usb-накопитель": ["usb-накопитель", "usb накопитель", "usb-флеш", "flash", "usb-носитель", "на usb", "usb", "флеш"],
}

# values that really contradict an "eq" requirement; anything else unrecognised is "no data", not a mismatch
OPPOSITE = {
    "электрографическая": ["струйн", "inkjet", "термо", "матрич"],
    "черно-белая": ["цветн", "color", "colour"],
}
OPTION = ("опци", "option", "доп. ", "приобретается отдельно", "докупается")

UNIT_MB = {"кб": 1 / 1024, "kb": 1 / 1024, "мб": 1, "mb": 1, "гб": 1024, "gb": 1024, "тб": 1024 * 1024, "tb": 1024 * 1024}


def norm(s):
    return re.sub(r"\s+", " ", str(s).lower().replace("ё", "е")).strip()


def first_number(s):
    s2 = str(s).replace(" ", " ")
    s2 = re.sub(r"(\d)\s+(\d{3})(?!\d)", r"\1\2", s2)  # 80 000 -> 80000
    s2 = re.sub(r"\b(\d{1,3})((?:,\d{3})+)(?![\d,])", lambda m: m.group(1) + m.group(2).replace(",", ""), s2)  # 100,000 -> 100000
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(k|к|тыс\.?)?(?![a-zа-я0-9])", s2, re.I)
    if not m:
        nums = re.findall(r"\d+(?:[.,]\d+)?", s2)
        if not nums:
            return None
        return float(nums[0].replace(",", "."))
    # 1200x1200 dpi -> both equal usually; take first. "16K" MAC addresses / "4K" VLAN / "16 тыс." -> x1000 (10.12)
    first = re.search(r"\d+(?:[.,]\d+)?", s2)
    v = float(first.group(0).replace(",", "."))
    if first.start() == m.start() and m.group(2):
        v *= 1000
    return v


def _to_unit(value_str, req_unit, req_name):
    """Convert memory units when the value says ГБ and requirement is in МБ (and back)."""
    v = first_number(value_str)
    if v is None:
        return None
    vl = norm(value_str)
    target = norm(req_unit) or norm(req_name)
    tgt = "мб" if ("мегабайт" in target or "мб" in target) else ("гб" if ("гигабайт" in target or "гб" in target) else None)
    if tgt:
        for u, k in UNIT_MB.items():
            if re.search(r"\d\s*" + u + r"\b", vl) or vl.endswith(u):
                return v * k / UNIT_MB[tgt]
    # rack units: "1.7 in (44 mm)" / "1U" vs "1 U" (10.12, switches)
    if re.sub(r"[.\s]", "", norm(req_unit)) in ("u", "юнит", "юнитов"):
        mu = re.search(r"(\d+(?:[.,]\d+)?)\s*u\b", vl)
        if mu:
            return float(mu.group(1).replace(",", "."))
        mm = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:mm|мм)", vl)
        if mm:
            return float(round(float(mm.group(1).replace(",", ".")) / 44.45))
    # mass and length: 1770 гр vs ≤ 2,0 кг, 250 мм vs ≥ 20 см
    for units in ({"мг": 0.001, "г": 1, "гр": 1, "g": 1, "кг": 1000, "kg": 1000},
                  {"мм": 1, "mm": 1, "см": 10, "cm": 10, "м": 1000, "m": 1000}):
        t = re.sub(r"[.\s]", "", target)
        if t in units:
            m = re.search(r"\d\s*([a-zа-я]+)", vl)
            if m and m.group(1) in units and m.group(1) != t:
                return v * units[m.group(1)] / units[t]
    return v


FSTEC_OS = ("astra", "астра", "ред ос", "red os", "редос", "альт", "alt linux", "роса", "rosa")

A_SIZES = {6: (105, 148), 5: (148, 210), 4: (210, 297), 3: (297, 420), 2: (420, 594), 1: (594, 841), 0: (841, 1189)}


def _a_format_from_mm(val):
    """Largest ISO A format that fits into the stated area (Letter/Legal-size glass 216x297/356 covers A4)."""
    m = re.search(r"(\d{2,4}(?:[.,]\d+)?)\s*[xх×*]\s*(\d{2,4}(?:[.,]\d+)?)\s*(мм|mm|см|cm)?", str(val).lower())
    if not m:
        return None
    a, b = float(m.group(1).replace(",", ".")), float(m.group(2).replace(",", "."))
    if m.group(3) in ("см", "cm"):
        a, b = a * 10, b * 10
    w, h = sorted((a, b))
    best = None
    for n in sorted(A_SIZES, reverse=True):  # A6 .. A0
        fw, fh = A_SIZES[n]
        if w >= fw - 3 and h >= fh - 3:
            best = n
    return best


# a quote about another function is not evidence: "двусторонняя печать" says nothing about duplex scanning
FAMILIES = [("скан", "печат", "копир"), ("оперативн", "накопител")]


def wrong_mapping(req_name, quote):
    n, q = norm(req_name), norm(quote)
    for fam in FAMILIES:
        mine = [w for w in fam if w in n]
        if len(mine) == 1 and mine[0] not in q and any(w in q for w in fam if w != mine[0]):
            return True
    return False


def is_yes(v):
    n = norm(v)
    if any(n.startswith(x) for x in NO) or n in NO:
        return False
    if any(x in n for x in YES) or re.search(r"\d", n):
        return True
    return None


EN = {"оптическ": ["optical"], "лазерн": ["laser"], "мембран": ["membrane"], "механическ": ["mechanical"],
      "беспровод": ["wireless", "bluetooth", "радио", "2.4 ггц", "2,4 ггц", "2.4 ghz", "2.4ghz"],
      "проводн": ["wired", "usb-кабел", "проводное"], "черн": ["black"], "бел": ["white"],
      "акк": ["rechargeable", "li-po", "li-ion", "lipo", "аккумулятор", "встроенный аккумулятор"],  # also typo «аккамулятор»
      "батаре": ["battery", "aa", "aaa"]}


def _stem(w):
    """Crude Russian stem so that gender/case forms match: оптический ~ оптическая, мембранные ~ мембранная."""
    return w[:-2] if len(w) > 6 else w


def _contains(found, req_value):
    f = norm(found)
    rv = norm(req_value)
    keys = list(SYN.get(rv, [rv]))
    if rv not in SYN:  # no dictionary for this value: word stems + English equivalents (any product category)
        words = [w for w in re.findall(r"[a-zа-я0-9]+", rv) if len(w) > 2]
        if words and all(_stem(w) in f or any(e in f for k in EN if _stem(w).startswith(k) for e in EN[k]) for w in words):
            return True
    return any(k in f for k in keys)


SUPPLY_RE = re.compile(r"в комплект|комплект(е|а)? поставки|поставляем\w* с оборудованием|в поставку", re.I)


def is_supply(req):
    """Delivery-set rows (starter cartridge, cables, number of cartridges/drums shipped) are contract terms,
    not properties of the model: the supplier must complete the delivery, so they never rule a model out."""
    return bool(SUPPLY_RE.search(req.get("name", "")))


def compare(req, spec):
    """spec: {"value","quote","url"} or None. Returns verdict dict."""
    v = _compare(req, spec)
    if is_supply(req) and v["status"] != "ok":
        fact = f" У источника: «{v['found']}»." if v.get("found") else ""
        v = {**v, "status": "supply", "reason": "Комплектация: обеспечивает поставщик, проверить в заявке участника." + fact}
    return v


def _compare(req, spec):
    base = {"req_id": req["id"], "name": req["name"], "required": _req_text(req)}
    if not spec or spec.get("value") in (None, ""):
        return {**base, "status": "no_data", "found": "", "reason": "нет данных в проверенных источниках, запросить у поставщика"}
    val = str(spec["value"])
    out = {**base, "found": val, "url": spec.get("url", ""), "quote": spec.get("quote", ""), "source": spec.get("label", "")}
    op = req["op"]
    try:
        if op == "bool" and "фстэк" in norm(req["name"]):
            # the vendor never writes "ФСТЭК": it lists supported OS; Astra Linux SE, РЕД ОС, Альт are FSTEC-certified
            if any(k in norm(val + " " + spec.get("quote", "")) for k in FSTEC_OS):
                return {**out, "status": "ok", "reason": "в списке поддерживаемых ОС есть сертифицированная ФСТЭК ОС"}
        if op == "bool":
            if any(x in norm(val) for x in OPTION) or any(x in norm(spec.get("quote", "")) for x in OPTION):
                return {**out, "status": "no_data", "reason": f"«{val}»: опция, уточнить у поставщика, входит ли в поставку"}
            want = norm(req["values"][0]) == "да"
            y = is_yes(val)
            if y is None:
                return {**out, "status": "no_data", "reason": f"значение «{val}» не позволяет определить наличие"}
            ok = (y == want)
            return {**out, "status": "ok" if ok else "fail", "reason": "" if ok else f"требуется «{req['values'][0]}», указано «{val}»"}
        if op in (">=", "<=", ">", "<", "="):
            need = first_number(req["values"][0])
            got = _to_unit(val, req.get("unit", ""), req["name"])
            if got is None:
                return {**out, "status": "no_data", "reason": f"в значении «{val}» нет числа"}
            ok = {">=": got >= need, "<=": got <= need, ">": got > need, "<": got < need, "=": got == need}[op]
            sign = {">=": "≥", "<=": "≤", ">": ">", "<": "<", "=": "="}[op]
            g = int(got) if got == int(got) else round(got, 2)
            n = int(need) if need == int(need) else need
            note = ""
            if op == ">=" and re.search(r"\bдо\b", norm(val)):
                note = " (указано «до», это максимум)"
            return {**out, "status": "ok" if ok else "fail",
                    "reason": (f"{g} {sign} {n}{note}" if ok else f"{g} не {sign} {n}: не соответствует")}
        if op == "range":
            got = _to_unit(val, req.get("unit", ""), req["name"])
            if got is None:
                return {**out, "status": "no_data", "reason": f"в значении «{val}» нет числа"}
            ok, bad = True, ""
            for b in req["values"]:
                m = re.match(r"^\s*(≥|>=|>|≤|<=|<)\s*(.+)$", str(b))
                if not m:
                    continue
                sg, n = m.group(1).replace(">=", "≥").replace("<=", "≤"), first_number(m.group(2))
                if n is None:
                    continue
                good = {"≥": got >= n, ">": got > n, "≤": got <= n, "<": got < n}[sg]
                if not good:
                    ok, bad = False, f"{sg} {int(n) if n == int(n) else n}"
            g = int(got) if got == int(got) else round(got, 2)
            rt = " и ".join(req["values"])
            return {**out, "status": "ok" if ok else "fail",
                    "reason": (f"{g} в диапазоне {rt}" if ok else f"{g} не {bad}: вне диапазона {rt}")}
        if op == "scale_min":
            need = req["values"][0].upper().replace(" ", "").replace("А", "A")
            m = re.search(r"\bA\+{0,3}|\b[B-G]\b", val.upper().replace("А", "A"))
            if not m:
                return {**out, "status": "no_data", "reason": f"класс не найден в «{val}»"}
            got = m.group(0)
            ok = ENERGY.index(got) >= ENERGY.index(need) if need in ENERGY and got in ENERGY else False
            return {**out, "status": "ok" if ok else "fail", "reason": f"класс {got} {'не ниже' if ok else 'ниже'} {need}"}
        if op == "eq":
            # paper formats: a bigger max format covers the smaller one (A3 prints A4)
            fm = lambda x: re.search(r"\b[AА]([0-6])\b", str(x).upper())
            fn, fv = fm(req["values"][0]), fm(val)
            if fn and not fv:
                a = _a_format_from_mm(val)  # "216 x 297 мм" -> A4
                if a is not None:
                    fv = re.search(r"([0-6])", str(a))
                    ok = a <= int(fn.group(1))
                    return {**out, "status": "ok" if ok else "fail",
                            "reason": f"размер «{val}» вмещает формат A{a}" + ("" if ok else f", требуется A{fn.group(1)}")}
            if fn and fv:
                ok = int(fv.group(1)) <= int(fn.group(1))
                return {**out, "status": "ok" if ok else "fail",
                        "reason": (f"формат A{fv.group(1)} включает A{fn.group(1)}" if ok and fv.group(1) != fn.group(1) else "") if ok else f"требуется A{fn.group(1)}, у модели только A{fv.group(1)}"}
            if fn and not fv:
                return {**out, "status": "no_data", "reason": f"формат в «{val}» не указан"}
            ok = _contains(val, req["values"][0])
            if ok:
                return {**out, "status": "ok", "reason": ""}
            opp = OPPOSITE.get(norm(req["values"][0]), [])
            if any(k in norm(val) for k in opp):
                return {**out, "status": "fail", "reason": f"требуется «{req['values'][0]}», указано «{val}»"}
            return {**out, "status": "no_data", "reason": f"«{val}» не подтверждает «{req['values'][0]}», уточнить"}
        if op == "all_of":
            missing = [v for v in req["values"] if not _contains(val, v)]
            if not missing:
                return {**out, "status": "ok", "reason": ""}
            # absence of a mention is not proof of absence: ask the supplier
            return {**out, "status": "no_data", "reason": "в источнике не подтверждено: " + ", ".join(missing)}
    except Exception as e:
        return {**out, "status": "no_data", "reason": f"ошибка сравнения: {e}"}
    return {**out, "status": "no_data", "reason": "неизвестный тип требования"}


def _req_text(req):
    if req.get("op") == "range":
        return (" и ".join(req["values"]) + (" " + req["unit"] if req.get("unit") else "")).strip()
    sign = {">=": "≥ ", "<=": "≤ ", ">": "> ", "<": "< ", "=": "", "scale_min": "не ниже ", "bool": "", "eq": "", "all_of": ""}.get(req["op"], "")
    return (sign + ", ".join(req["values"]) + (" " + req["unit"] if req.get("unit") else "")).strip()


def summarize(verdicts):
    s = {"ok": 0, "fail": 0, "no_data": 0, "supply": 0}
    for v in verdicts:
        s[v["status"]] = s.get(v["status"], 0) + 1
    s["verdict"] = "не соответствует" if s["fail"] else ("соответствует" if not s["no_data"] else "требует уточнения")
    return s
