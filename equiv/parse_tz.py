"""Parse a procurement spec (ТЗ) into requirements.

Main path: tables in docx/xlsx are read by code (rows at any nesting depth).
Fallback: free text goes to the LLM with a strict schema (llm.extract_requirements_text).
"""
import io
import re
from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

HEADER_WORDS = ("наименование", "значение", "единица", "№ п", "производитель", "код позиции", "характеристик")


def _cell_text(tc):
    """Text of a cell without text of tables nested inside it."""
    parts = []
    for t in tc.iter(W + "t"):
        p = t.getparent()
        nested = False
        while p is not None and p is not tc:
            if p.tag == W + "tbl":
                nested = True
                break
            p = p.getparent()
        if not nested:
            parts.append(t.text or "")
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _depth(el):
    d = 0
    p = el.getparent()
    while p is not None:
        if p.tag == W + "tbl":
            d += 1
        p = p.getparent()
    return d


def _leaf_rows_docx(data: bytes):
    import docx
    d = docx.Document(io.BytesIO(data))
    body = d.element.body
    rows = []
    for tr in body.iter(W + "tr"):
        cells = []
        for tc in tr.iter(W + "tc"):
            p = tc.getparent()
            while p is not None and p.tag != W + "tr":
                p = p.getparent()
            if p is not tr:
                continue
            t = _cell_text(tc)
            if t and (not cells or cells[-1] != t):
                cells.append(t)
        if cells:
            rows.append((_depth(tr), cells))
    paras = [p.text for p in d.paragraphs if p.text.strip()]
    return rows, paras


def _leaf_rows_xlsx(data: bytes):
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    rows = []
    for ws in wb.worksheets:
        for r in ws.iter_rows(values_only=True):
            cells = []
            for v in r:
                if v is None:
                    continue
                t = re.sub(r"\s+", " ", str(v)).strip()
                if t and (not cells or cells[-1] != t):
                    cells.append(t)
            if cells:
                rows.append((1, cells))
    return rows, []


def _leaf_rows_pdf(data: bytes):
    import fitz
    doc = fitz.open(stream=data, filetype="pdf")
    rows, paras = [], []
    full = " ".join(re.sub(r"\s+", " ", pg.get_text()) for pg in doc).lower()
    for page in doc:
        try:
            for tb in page.find_tables().tables:
                prev = None
                for r in tb.extract():
                    r = [re.sub(r"\s+", " ", c).strip() if c else c for c in r]
                    if prev is not None and len(r) == len(prev) and _pdf_continuation(r):
                        prev[:] = [_pdf_join(a, b, full) for a, b in zip(prev, r)]  # cell text wrapped onto a new PDF row
                        continue
                    if prev is not None:
                        cells = [c for c in prev if c]
                        if cells:
                            rows.append((1, cells))
                    prev = list(r)
                if prev is not None and [c for c in prev if c]:
                    rows.append((1, [c for c in prev if c]))
        except Exception:
            pass
        paras.append(page.get_text())
    return rows, paras


def _pdf_continuation(r):
    """A PDF table row that only continues the previous row's wrapped text: its first text starts lowercase."""
    if r[0] is None:
        return False
    first = next((c for c in r if c), "")
    return bool(first) and first[0].isalpha() and first[0].islower()


def _pdf_join(a, b, full):
    if not b:
        return a
    if not a:
        return b
    wa, wb = re.findall(r"\w+$", a), re.findall(r"^\w+", b)
    if wa and wb and (wa[0] + wb[0]).lower() in full and len(wa[0]) > 2:
        return a + b  # word broken mid-way: "автоматиче" + "ской" -> "автоматической"
    return a + " " + b


KTRU_RE = re.compile(r"\d{2}\.\d{2}\.\d{2}\.\d{3}-\d{8}")


_LO = {"≥": "≥", ">=": "≥", "не менее": "≥", "не меньше": "≥", "от": "≥", ">": ">", "более": ">", "больше": ">", "свыше": ">"}
_HI = {"≤": "≤", "<=": "≤", "не более": "≤", "не больше": "≤", "до": "≤", "<": "<", "менее": "<", "меньше": "<"}
_NUM = r"(\d+(?:[.,]\d+)?)"


def parse_range(s):
    """KTRU ranges: '> 500 и ≤ 750', '≥ 1,5 и < 2', 'более 500 до 750', 'от 500 до 750' -> ['> 500', '≤ 750']."""
    t = str(s).strip().lower().replace("&gt;", ">").replace("&lt;", "<")
    lo = "|".join(sorted(map(re.escape, _LO), key=len, reverse=True))
    hi = "|".join(sorted(map(re.escape, _HI), key=len, reverse=True))
    m = re.fullmatch(rf"({lo})\s*{_NUM}\s*(?:и|,|;)?\s*({hi})\s*{_NUM}(?:\s*[a-zа-яё/%\"]{{0,12}})?", t)
    if not m:
        return None
    return [f"{_LO[m.group(1)]} {m.group(2)}", f"{_HI[m.group(3)]} {m.group(4)}"]


def parse_value(raw: str):
    """'≥ 40' -> ('>=', ['40']); 'Не ниже A++' -> ('scale_min', ['A++']); 'Да' -> ('bool', ['Да'])."""
    s = raw.strip()
    low = s.lower()
    rng = parse_range(s)
    if rng:
        return "range", rng
    m = re.match(r"^(≥|>=|не менее|не меньше|от(?=\s*[\d-]))\s*(.+)$", low)
    if m:
        return ">=", [s[len(s) - len(m.group(2)):].strip()]
    m = re.match(r"^(≤|<=|не более|не больше|до(?=\s*[\d-]))\s*(.+)$", low)
    if m:
        return "<=", [s[len(s) - len(m.group(2)):].strip()]
    m = re.match(r"^(>)\s*(.+)$", low)
    if m:
        return ">", [m.group(2).strip()]
    m = re.match(r"^(<)\s*(.+)$", low)
    if m:
        return "<", [m.group(2).strip()]
    m = re.match(r"^не ниже\s+(.+)$", low)
    if m:
        return "scale_min", [s[-len(m.group(1)):].strip()]
    if low in ("да", "нет", "наличие", "отсутствие"):
        return "bool", ["Да" if low in ("да", "наличие") else "Нет"]
    if re.fullmatch(r"[\d.,\s]+", s):
        return "=", [s]
    return "eq", [s]


UNIT_WORDS = ("секунда", "штука", "гигабайт", "мегабайт", "килобайт", "терабайт", "лист", "страниц", "ватт", "килограмм",
              "грамм", "миллиметр", "сантиметр", "метр", "дюйм", "точек на дюйм", "процент", "герц", "гигагерц", "мегагерц",
              "час", "минута", "литр", "кубический", "вольт", "ампер", "бит", "пиксел", "кадр", "условная единица", "градус")


def _is_unit(t):
    tl = t.lower().strip()
    return len(tl) <= 30 and any(tl.startswith(u) for u in UNIT_WORDS) and not re.search(r"\d", tl)


def _scan_meta(cells, meta):
    for c in cells:
        m = KTRU_RE.search(c)
        if m and not meta["ktru"]:
            meta["ktru"] = m.group(0)
            # EIS form: "1 | Беспилотный летательный аппарат (дрон) | 26.51.53.190-... | 1.00 | шт" -> name before the code
            i = cells.index(c)
            if not meta["product"] and i > 0 and not re.fullmatch(r"[\d.,\s]+", cells[i - 1]) and len(cells[i - 1]) <= 120:
                meta["product"] = cells[i - 1].strip()
        if re.search(r"\(\s*\d+\s*шт", c) and not meta["product"]:
            meta["product"] = re.sub(r"\s*\(.*$", "", c).strip()


def _finish(reqs):
    out = []
    for r in reqs:
        raw = [x for x in r["raw"] if x]
        if not raw:
            continue
        if len(raw) == 1:
            op, vals = parse_value(raw[0])
        else:
            op, vals = "all_of", raw
        unit = r["unit"]
        name = r["name"].rstrip(" ,")
        m = re.search(r",\s*([^,]{1,12})$", name)
        if not unit and m and re.search(r"(стр|dpi|мм|см|гб|мб|вт|кг|сек|мин|%|шт|дюйм|гц)", m.group(1).lower()):
            unit = m.group(1).replace(" ", "")
        out.append({"id": f"r{len(out)+1:02d}", "name": name, "op": op, "values": vals, "unit": unit, "src": r["src"]})
    return out


# EIS "Описание объекта закупки" (11.12, drone TZ): each name row carries the filling instruction cell
# ("Значение характеристики не может изменяться участником закупки"); it is not data and broke the nested layout.
INSTR_RE = re.compile(r"участник\w* закупки (не может|указывает|вправе)|не может изменяться участник|инструкция по заполнению", re.I)


def _clean_rows(rows):
    rows = [(d, [c for c in cells if not INSTR_RE.search(c)]) for d, cells in rows]
    return [(d, cells) for d, cells in rows if cells]


def _name_depth(rows):
    from collections import Counter
    pairs = Counter()
    for (d1, c1), (d2, c2) in zip(rows, rows[1:]):
        if (len(c1) == 1 or (len(c1) == 2 and _is_unit(c1[1]))) and d2 > d1:
            pairs[d1] += 1
    return pairs.most_common(1)[0][0] if pairs and pairs.most_common(1)[0][1] >= 3 else None


POS_CODE = re.compile(r"^\d{2}\.\d{2}\.\d{2}(\.\d{3})?(-\d{8})?$")


def rows_to_positions(rows):
    """EIS TZ with several positions (11.12: 26 cartridges, 'системный блок + монитор + патч-корд'): split at
    position header rows '№ | name | code | qty | unit' above the name depth. Returns [] for a one-position TZ."""
    rows = _clean_rows(rows)
    nd = _name_depth(rows)
    if nd is None:
        return []
    starts = [i for i, (d, c) in enumerate(rows) if d < nd and len(c) >= 3 and re.fullmatch(r"\d{1,3}\.?", c[0])
              and any(POS_CODE.match(x.strip()) for x in c[1:4])]
    if len(starts) < 2:
        return []
    out = []
    for k, i in enumerate(starts):
        chunk = rows[i:(starts[k + 1] if k + 1 < len(starts) else len(rows))]
        reqs, product, ktru = rows_to_requirements(chunk, nd=nd)
        if not ktru:
            ktru = next((x.strip() for x in chunk[0][1][1:4] if POS_CODE.match(x.strip())), "")
        if reqs:
            art = next((r["values"][0] for r in reqs if re.search(r"артикул|модел", r["name"], re.I) and r["values"]), "")
            out.append({"n": chunk[0][1][0].rstrip("."), "product": product or chunk[0][1][1], "ktru": ktru,
                        "label": art, "requirements": reqs})
    return out if len(out) >= 2 else []


def rows_to_requirements(rows, nd=None):
    rows = _clean_rows(rows)
    meta = {"product": "", "ktru": ""}
    for _, cells in rows:
        _scan_meta(cells, meta)
    # nested layout: single-cell rows; names sit at depth N, values/units at N+1
    reqs = []
    nd = nd or _name_depth(rows)
    if nd is not None:
        cur = None
        for i, (d, cells) in enumerate(rows):
            if d < nd:
                cur = None
                continue
            if d == nd:
                if len(cells) == 1 or (len(cells) == 2 and _is_unit(cells[1])):
                    cur = {"name": cells[0], "raw": [], "unit": cells[1] if len(cells) == 2 else "", "src": f"строка таблицы {i+1}"}
                    reqs.append(cur)
                else:
                    cur = None
                continue
            if cur is None:
                continue
            for c in cells:
                if _is_unit(c):
                    cur["unit"] = c
                else:
                    cur["raw"].append(c)
        return _finish(reqs), meta["product"], meta["ktru"]
    # flat layout: name | value | unit in one row
    unit_col = False  # header announced a separate unit column (agency's equivalence table form)
    for i, (d, cells) in enumerate(rows):
        joined = " | ".join(cells).lower()
        if any(h in joined for h in HEADER_WORDS):
            unit_col = unit_col or "единица измерения" in joined
            continue
        lead = 0  # only a LEADING bare number is the row's "№ п/п"; later bare numbers are values ("24" шт.)
        while lead < len(cells) and re.fullmatch(r"\d{1,3}\.?", cells[lead]):
            lead += 1
        cs = [c for c in cells[lead:] if not KTRU_RE.fullmatch(c)
              and not re.search(r"\(\s*\d+\s*шт", c) and "ктру" not in c.lower()]
        if len(cs) >= 2:
            unit = ""
            rest = cs[1:]
            if len(rest) >= 2 and (_is_unit(rest[-1]) or (unit_col and len(rest[-1]) <= 15 and not re.search(r"\d", rest[-1]))):
                unit = rest.pop()
                unit = "" if unit.strip() in ("—", "-", "–") else unit
            reqs.append({"name": cs[0], "raw": rest[:1] if len(rest) == 1 else rest, "unit": unit, "src": f"строка таблицы {i+1}"})
    return _finish(reqs), meta["product"], meta["ktru"]


def parse_file(filename: str, data: bytes):
    fn = filename.lower()
    if fn.endswith(".docx"):
        rows, paras = _leaf_rows_docx(data)
    elif fn.endswith((".xlsx", ".xlsm")):
        rows, paras = _leaf_rows_xlsx(data)
    elif fn.endswith(".pdf"):
        rows, paras = _leaf_rows_pdf(data)
    else:
        rows, paras = [], [data.decode("utf-8", "ignore")]
    positions = rows_to_positions(rows)
    if positions:
        p0 = positions[0]
        return {"product": p0["product"], "ktru": p0["ktru"], "requirements": p0["requirements"],
                "method": f"таблица (код), позиций: {len(positions)}", "positions": positions}
    reqs, product, ktru = rows_to_requirements(rows)
    method = "таблица (код)"
    if len(reqs) < 3:
        from .llm import extract_requirements_text
        text = "\n".join(" | ".join(r[1]) for r in rows) + "\n" + "\n".join(paras)
        reqs, product2 = extract_requirements_text(text[:20000])
        product = product or product2
        method = "свободный текст (LLM, проверено схемой)"
    return {"product": product or "Товар", "ktru": ktru, "requirements": _tidy(reqs), "method": method}


def _tidy(reqs):
    """Normalise LLM-extracted free-text requirements: True/False -> Да/Нет, "100гц" -> 100 + unit Гц."""
    for r in reqs:
        vals = [str(v).strip() for v in r.get("values") or []]
        # ranges (10.12-11.12, drones): "> 500 и ≤ 750" must stay a range, not "не ниже 500, 750"
        joined = " ".join(vals)
        rng = parse_range(joined) or (parse_range(vals[0]) if len(vals) == 1 else None)
        if rng is None and r.get("op") in (">", ">=", "<", "<=") and len(vals) == 1:
            rng = parse_range(f"{r['op']} {vals[0]}")
        if rng is None and r.get("op") == "range" and len(vals) == 2:
            rng = [v if re.match(r"^[<>≤≥]", v) else s + " " + v for v, s in zip(vals, ("≥", "≤"))]
        if rng is None and r.get("op") in ("scale_min", ">=", "<=", "=") and len(vals) == 2 \
                and all(re.fullmatch(r"\d+(?:[.,]\d+)?", v) for v in vals):
            rng = [f"≥ {vals[0]}", f"≤ {vals[1]}"]
        if rng:
            r["op"], r["values"] = "range", rng
            continue
        YES, NO = ("true", "да", "есть", "имеется", "наличие", "присутствует", "поддерживается"), ("false", "нет", "отсутствует")
        if r.get("op") == "bool" or all(v.lower() in ("true", "false") for v in vals if v):
            if vals and all(v.lower() in YES + NO for v in vals):
                r["op"] = "bool"
                vals = ["Да" if vals[0].lower() in YES else "Нет"]
        elif r.get("op") in ("=", ">=", "<=", ">", "<") and len(vals) == 1:
            m = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*([a-zа-яё/%\"]{1,8})", vals[0], re.I)
            if m:
                vals = [m.group(1).replace(",", ".")]
                r["unit"] = r.get("unit") or m.group(2)
        r["values"] = vals
    return reqs
