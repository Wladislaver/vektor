"""Import a GISP registry export (PP 719 'valid only' xlsx, ~500k rows) into data/gisp.sqlite.
Usage: python tools/gisp_import.py <export.xlsx>"""
import os, sqlite3, sys, time
import openpyxl
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from equiv import gisp

src, dst = sys.argv[1], gisp.DB
tmp = str(dst) + ".tmp"
if os.path.exists(tmp):
    os.remove(tmp)
db = sqlite3.connect(tmp)
db.execute("create table reg(okpd2 text, regnum text, company text, inn text, name text, norm text, valid_to text)")
ws = openpyxl.load_workbook(src, read_only=True).active
hdr, n, t = None, 0, time.time()
batch = []
for r in ws.iter_rows(values_only=True):
    if hdr is None:
        if r and any(c and "ОКПД" in str(c) for c in r):
            hdr = [str(c) for c in r]
            I = {k: hdr.index(k) for k in ("ОКПД2", "Реестровый номер", "Предприятие", "ИНН", "Наименование продукции", "Срок действия")}
        continue
    g = lambda k: "" if r[I[k]] is None else str(r[I[k]])
    name = g("Наименование продукции")
    batch.append((g("ОКПД2"), g("Реестровый номер"), g("Предприятие"), g("ИНН"), name, gisp._n(name), g("Срок действия")))
    n += 1
    if len(batch) >= 20000:
        db.executemany("insert into reg values (?,?,?,?,?,?,?)", batch); batch = []
db.executemany("insert into reg values (?,?,?,?,?,?,?)", batch)
db.execute("create index i_okpd on reg(okpd2)")
db.commit(); db.close()
os.replace(tmp, dst)
print("rows", n, "sec", int(time.time() - t))
