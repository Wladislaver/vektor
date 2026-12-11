"""Reports: Word report with verdicts and evidence, Excel matrix, filled equivalence table in the agency form."""
import copy
import io
import re
import docx
from docx.shared import Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
import openpyxl
from openpyxl.styles import PatternFill, Alignment, Font

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
ST = {"ok": "соответствует", "fail": "НЕ соответствует", "no_data": "нет данных", "supply": "обеспечивает поставщик"}
COL = {"ok": "C6EFCE", "fail": "FFC7CE", "no_data": "E7E6E6", "supply": "DDEBF7"}


def _shade(cell, hexcolor):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = tcPr.makeelement(W + "shd", {W + "val": "clear", W + "color": "auto", W + "fill": hexcolor})
    tcPr.append(shd)


def word_report(title, product, ktru, results, extra_note=""):
    d = docx.Document()
    st = d.styles["Normal"]
    st.font.name = "Times New Roman"
    st.font.size = Pt(10)
    d.add_heading(title, 1)
    d.add_paragraph(f"Товар: {product}. КТРУ: {ktru or 'не указан'}. Проверено моделей: {len(results)}.")
    d.add_paragraph("Значения взяты только из источников белого списка (сайт производителя, PDF-паспорт, крупные магазины); "
                    "каждое значение подтверждено дословной цитатой со страницы. «Нет данных» означает, что значение "
                    "не найдено в открытых источниках и его нужно запросить у поставщика. «Обеспечивает поставщик»: требование к комплектации поставки "
                    "(картриджи, кабели), это условие контракта, а не характеристика модели, проверяется по заявке участника. Решение принимает специалист.")
    if extra_note:
        d.add_paragraph(extra_note)
    for r in results:
        s = r["summary"]
        h = d.add_heading(f"{r['model']}{'  [РФ]' if r.get('russian') else ''}: {s['verdict'].upper()}", 2)
        d.add_paragraph(f"Соответствует: {s['ok']}, не соответствует: {s['fail']}, нет данных: {s['no_data']}, комплектация (обеспечивает поставщик): {s.get('supply', 0)}.")
        fails = [v for v in r["verdicts"] if v["status"] == "fail"]
        if fails:
            d.add_paragraph("Несоответствия:", style=None).runs[0].bold = True
            for v in fails:
                p = d.add_paragraph(style="List Bullet")
                p.add_run(f"{v['name']}: ").bold = True
                p.add_run(f"требуется {v['required']}, у модели «{v.get('found','')}». {v.get('reason','')}. Источник: {v.get('url','')}")
        t = d.add_table(rows=1, cols=5)
        t.style = "Table Grid"
        for i, h_ in enumerate(["Характеристика", "Требование", "У модели", "Вердикт", "Источник и цитата"]):
            t.rows[0].cells[i].text = h_
        for v in r["verdicts"]:
            c = t.add_row().cells
            c[0].text = v["name"]
            c[1].text = v["required"]
            c[2].text = str(v.get("found", ""))
            c[3].text = ST[v["status"]] + (f": {v['reason']}" if v.get("reason") else "")
            c[4].text = (f"«{v.get('quote','')}» {v.get('url','')}" if v.get("url") else "")
            _shade(c[3], COL[v["status"]])
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def excel_matrix(requirements, results):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Матрица"
    ws.append(["Характеристика", "Требование"] + [r["model"] + (" [РФ]" if r.get("russian") else "") for r in results])
    for i, req in enumerate(requirements):
        row = [req["name"], results[0]["verdicts"][i]["required"] if results else ""]
        for r in results:
            v = r["verdicts"][i]
            row.append(f"{v.get('found','') or '-'} ({ST[v['status']]})")
        ws.append(row)
        for j, r in enumerate(results):
            ws.cell(ws.max_row, 3 + j).fill = PatternFill("solid", fgColor=COL[r["verdicts"][i]["status"]])
    ws.append([])
    ws.append(["ИТОГ", ""] + [r["summary"]["verdict"] for r in results])
    for col, w in zip("ABCDEFGH", [55, 22, 30, 30, 30, 30, 30, 30]):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows():
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws2 = wb.create_sheet("Источники")
    ws2.append(["Модель", "Характеристика", "Значение", "Цитата", "URL"])
    for r in results:
        for v in r["verdicts"]:
            if v.get("url"):
                ws2.append([r["model"], v["name"], v.get("found", ""), v.get("quote", ""), v.get("url", "")])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _set_cell_text(tc, text):
    """Replace the cell's own paragraphs text (keep nested tables untouched)."""
    paras = [p for p in tc.findall(W + "p")]
    if not paras:
        return
    first = paras[0]
    for p in paras[1:]:
        tc.remove(p)
    runs = first.findall(W + "r")
    for r in runs[1:]:
        first.remove(r)
    if not runs:
        r = first.makeelement(W + "r", {})
        first.append(r)
        runs = [r]
    r = runs[0]
    for t in r.findall(W + "t"):
        r.remove(t)
    for br in r.findall(W + "br"):
        r.remove(br)
    lines = text.split("\n")
    for k, line in enumerate(lines):
        if k:
            r.append(r.makeelement(W + "br", {}))
        t = r.makeelement(W + "t", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
        t.text = line
        r.append(t)


def fill_equivalence_form(template_bytes, picked):
    """Fill 'Производитель 1/2/3' cells of the agency form with picked models."""
    d = docx.Document(io.BytesIO(template_bytes))
    body = d.element.body
    ktru_re = re.compile(r"\d{2}\.\d{2}\.\d{2}\.\d{3}-\d{8}")
    for tbl in body.findall(".//" + W + "tbl"):
        for tr in tbl.findall(W + "tr"):
            txt = "".join(t.text or "" for t in tr.iter(W + "t"))
            if not ktru_re.search(txt):
                continue
            tcs = tr.findall(W + "tc")
            # manufacturer cells: last 3 top-level cells
            targets = tcs[-3:]
            for i, tc in enumerate(targets):
                if i < len(picked):
                    r = picked[i]
                    _set_cell_text(tc, f"{r.get('manufacturer') or r['model'].split()[0]}\n{r.get('country','')}\n{r['model']}".strip())
                else:
                    _set_cell_text(tc, "не найдено")
            _normalize_fonts(d)
            b = io.BytesIO()
            d.save(b)
            return b.getvalue()
    return None


def _normalize_fonts(d, font="Times New Roman"):
    """One font everywhere (agency documents use Times New Roman) and one size inside each table:
    runs without an explicit size get the table's dominant size, so filled cells match the template."""
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    import collections

    def set_font(rpr):
        rf = rpr.find(qn("w:rFonts"))
        if rf is None:
            rf = OxmlElement("w:rFonts")
            rpr.insert(0, rf)
        for a in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            rf.set(qn(a), font)
        for a in ("w:asciiTheme", "w:hAnsiTheme", "w:cstheme", "w:eastAsiaTheme"):
            if rf.get(qn(a)) is not None:
                del rf.attrib[qn(a)]

    # defaults + styles
    st = d.styles["Normal"]
    st.font.name = font
    set_font(st.element.get_or_add_rPr())
    dd = d.styles.element.find(qn("w:docDefaults"))
    if dd is not None:
        rpd = dd.find(qn("w:rPrDefault"))
        if rpd is not None and rpd.find(qn("w:rPr")) is not None:
            set_font(rpd.find(qn("w:rPr")))
    body = d.element.body
    for tbl in body.iter(qn("w:tbl")):
        sizes = collections.Counter(sz.get(qn("w:val")) for sz in tbl.iter(qn("w:sz")) if sz.getparent().tag == qn("w:rPr"))
        dom = sizes.most_common(1)[0][0] if sizes else None
        for r in tbl.iter(qn("w:r")):
            rpr = r.find(qn("w:rPr"))
            if rpr is None:
                rpr = OxmlElement("w:rPr")
                r.insert(0, rpr)
            if dom and rpr.find(qn("w:sz")) is None:
                sz = OxmlElement("w:sz"); sz.set(qn("w:val"), dom); rpr.append(sz)
                szc = OxmlElement("w:szCs"); szc.set(qn("w:val"), dom); rpr.append(szc)
    for r in body.iter(qn("w:r")):
        rpr = r.find(qn("w:rPr"))
        if rpr is None:
            rpr = OxmlElement("w:rPr")
            r.insert(0, rpr)
        set_font(rpr)


def _req_display(r):
    if r.get("op") == "range":
        return " и ".join(r.get("values") or [])
    sign = {">=": "≥ ", "<=": "≤ ", ">": "> ", "<": "< ", "scale_min": "не ниже "}.get(r.get("op"), "")
    vals = r.get("values") or []
    return (sign + ("; ".join(vals) if r.get("op") == "all_of" else ", ".join(vals))).strip()


def equivalence_table(product, ktru, requirements, picked, font="Times New Roman"):
    """Clean equivalence table in the agency's column layout, generated from scratch (the EIS template nests
    tables three levels deep and renders as broken stripes). One flat row per characteristic; each manufacturer
    column shows that model's confirmed value for the characteristic."""
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    from docx.shared import Mm

    d = docx.Document()
    sec = d.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = Mm(297), Mm(210)
    for side in ("left_margin", "right_margin"):
        setattr(sec, side, Mm(15))
    sec.top_margin = sec.bottom_margin = Mm(15)
    st = d.styles["Normal"]
    st.font.name = font
    st.font.size = Pt(10)
    st.paragraph_format.space_after = Pt(0)

    h = d.add_paragraph()
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = h.add_run("Таблица эквивалентности")
    run.bold = True
    run.font.size = Pt(14)
    sub = d.add_paragraph()
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub.add_run(f"{product}, " + (f"КТРУ {ktru}" if ktru else "КТРУ не указан")).font.size = Pt(11)
    sub.paragraph_format.space_after = Pt(8)

    makers = list(picked[:3]) + [None] * (3 - len(picked[:3]))
    n = len(requirements)
    t = d.add_table(rows=2 + n, cols=9)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    widths = [Mm(10), Mm(30), Mm(27), Mm(62), Mm(30), Mm(16), Mm(31), Mm(31), Mm(30)]
    t.autofit = False
    grid = t._tbl.tblGrid
    for i, gc in enumerate(grid.findall(qn("w:gridCol"))):
        gc.set(qn("w:w"), str(int(widths[i].twips)))
    for row in t.rows:
        for i, w in enumerate(widths):
            row.cells[i].width = w
    tblPr = t._tbl.tblPr
    lay = OxmlElement("w:tblLayout"); lay.set(qn("w:type"), "fixed"); tblPr.append(lay)
    mar = OxmlElement("w:tblCellMar")
    for side, v in (("top", 40), ("bottom", 40), ("left", 70), ("right", 70)):
        e = OxmlElement(f"w:{side}"); e.set(qn("w:w"), str(v)); e.set(qn("w:type"), "dxa"); mar.append(e)
    tblPr.append(mar)

    def put(cell, text, bold=False, size=9, align=WD_ALIGN_PARAGRAPH.CENTER, color=None):
        cell.text = ""
        p = cell.paragraphs[0]
        p.alignment = align
        for k, line in enumerate(str(text).split("\n")):
            if k:
                p.add_run().add_break()
            r = p.add_run(line)
            r.bold = bold
            r.font.size = Pt(size)
            if color:
                r.font.color.rgb = RGBColor.from_string(color)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER

    hdr = t.rows[0].cells
    for i, txt in enumerate(["№ п/п", "Наименование товара", "Код позиции КТРУ"]):
        put(hdr[i], txt, bold=True)
        hdr[i].merge(t.rows[1].cells[i])
        put(hdr[i], txt, bold=True)
    ch = hdr[3].merge(hdr[5])
    put(ch, "Характеристики товара", bold=True)
    for i, txt in enumerate(["Наименование характеристики", "Значение характеристики", "Ед. изм."]):
        put(t.rows[1].cells[3 + i], txt, bold=True)
    for k, m in enumerate(makers):
        top = hdr[6 + k]
        top.merge(t.rows[1].cells[6 + k])
        if m:
            maker = m.get("manufacturer") or m["model"].split()[0]
            country = m.get("country") or ""
            put(top, f"Производитель {k+1}\n{maker}" + (f", {country}" if country else "") + f"\n{m['model']}", bold=True)
        else:
            put(top, f"Производитель {k+1}\nне найден", bold=True)
    # header repeats on every page
    for r in t.rows[:2]:
        trPr = r._tr.get_or_add_trPr()
        e = OxmlElement("w:tblHeader")
        e.set(qn("w:val"), "true")
        trPr.append(e)
        for c in r.cells:
            _shade(c, "EDEFF3")

    vmap = [{v["req_id"]: v for v in (m.get("verdicts") or [])} if m else {} for m in makers]
    for i, req in enumerate(requirements):
        row = t.rows[2 + i].cells
        put(row[3], req.get("name", ""), align=WD_ALIGN_PARAGRAPH.LEFT)
        put(row[4], _req_display(req))
        put(row[5], req.get("unit", ""))
        for k, m in enumerate(makers):
            if not m:
                put(row[6 + k], "")
                continue
            v = vmap[k].get(req.get("id"))
            if not v or v.get("status") == "no_data":
                put(row[6 + k], "уточнить у поставщика")
            elif v.get("status") == "supply":
                put(row[6 + k], "обеспечивает поставщик")
            else:
                f = str(v.get("found") or ("соответствует" if v.get("status") == "ok" else ""))
                put(row[6 + k], f[:1].upper() + f[1:],
                    )
    # №, product and KTRU span all characteristic rows
    for col, txt in ((0, "1"), (1, product), (2, ktru or "КТРУ не указан")):
        c = t.rows[2].cells[col].merge(t.rows[1 + n].cells[col]) if n > 1 else t.rows[2].cells[col]
        put(c, txt)

    note = d.add_paragraph()
    note.paragraph_format.space_before = Pt(8)
    nr = note.add_run("Значения характеристик моделей подтверждены источниками (сайт производителя, паспорт изделия, "
                      "крупные магазины); ссылки и цитаты приведены в отчёте Вектора. «Уточнить у поставщика» означает, "
                      "что значение не опубликовано и запрашивается у участника закупки.")
    nr.font.size = Pt(9)
    nr.italic = True
    _normalize_fonts(d, font)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()
