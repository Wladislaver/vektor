"""Russian-origin flag from the GISP (Minpromtorg) registry PP 719.
gisp.gov.ru blocks automated access (403), so the full export ("Скачать только действующие (XLSX)") is downloaded
by hand once a day and imported with tools/gisp_import.py into data/gisp.sqlite (all product classes, ~500k rows).
The product class comes from the KTRU code of the tender (KTRU 26.20.18.000-... -> OKPD2 26.20.18)."""
import re
import sqlite3
import threading
from . import config

DB = config.ROOT / "data" / "gisp.sqlite"
_local = threading.local()


def _n(s):
    s = str(s).lower().replace("ё", "е")
    s = s.translate(str.maketrans("авекмнорстх", "abekmhopctx"))  # cyrillic look-alikes -> latin
    return re.sub(r"[^a-z0-9а-я]+", "", s)


def _db():
    if not DB.exists():
        return None
    if getattr(_local, "db", None) is None:
        _local.db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, check_same_thread=False)
    return _local.db


def available():
    return _db() is not None


def okpd2_from_ktru(ktru):
    m = re.match(r"\s*(\d{2}\.\d{2}\.\d{2})", str(ktru or ""))
    return m.group(1) if m else ""


def _codes(text):
    return [_n(t) for t in re.findall(r"[A-Za-zА-Яа-я0-9\-]+", str(text)) if re.search(r"\d", t) and len(_n(t)) >= 3]


def lookup(model, okpd2=""):
    """Registry record text if the model is registered. Brand must occur in the record name or company; the model
    code must equal the registered one or extend it with letters only (М247 covers М247e, but not М2470)."""
    db = _db()
    if db is None:
        return None
    words = [_n(w) for w in re.findall(r"[A-Za-zА-Яа-я]{4,}", model)]
    codes = _codes(model)
    if not codes or not words:
        return None
    q = "select regnum, company, name, okpd2, norm from reg where " + " or ".join(["norm like ?"] * len(words))
    args = [f"%{w}%" for w in words]
    if okpd2:
        q = f"select * from ({q}) where okpd2 like ?"
        args.append(okpd2 + "%")
    for regnum, company, name, ok, norm in db.execute(q, args):
        for rc in _codes(name):
            for c in codes:
                if c == rc or (c.startswith(rc) and c[len(rc):].isalpha()):
                    return f"№ {regnum}, {name} ({company}, ОКПД2 {ok})"
    return None


def stats(okpd2):
    db = _db()
    if db is None or not okpd2:
        return None
    return db.execute("select count(*), count(distinct company) from reg where okpd2 like ?", (okpd2 + "%",)).fetchone()
