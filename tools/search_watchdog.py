#!/usr/bin/env python3
"""Vektor search watchdog (Leha, V100, 10.12): every 10 min checks SearXNG via home IP and via VPS backup.
Alerts to Telegram when the home exit returns junk/nothing, at most once per hour per state."""
import json, os, subprocess, time, urllib.parse, urllib.request

STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "search_watchdog.json")
PRIMARY = "startpage,yahoo,bing,presearch,ask,mojeek"
BACKUP = "google vps,presearch vps,bing vps"
Q = ["Pantum M7310DW характеристики", "D-Link DGS-1510-28XMP"]  # hyphenated model: degraded bing answers with the letter D
def _env(name, path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")):
    """Secrets live in app/.env (not in git)."""
    if os.environ.get(name):
        return os.environ[name]
    try:
        for ln in open(path):
            if ln.startswith(name + "="):
                return ln.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


TOKEN = _env("ALERT_TG_TOKEN")
CHAT = _env("ALERT_TG_CHAT")


def check(engines):
    good, dead = 0, set()
    for q in Q:
        url = "http://127.0.0.1:8888/search?" + urllib.parse.urlencode(
            {"q": q, "format": "json", "language": "ru", "engines": engines})
        try:
            d = json.load(urllib.request.urlopen(url, timeout=30))
        except Exception:
            continue
        import re
        model = re.sub(r"[^a-z0-9]", "", q.split()[1].lower())
        good += sum(1 for x in d.get("results", []) if model in re.sub(r"[^a-z0-9]", "", (x.get("url", "") + x.get("title", "")).lower()))
        dead |= {e[0] for e in d.get("unresponsive_engines", [])}
    return good, dead


def tg(text):
    subprocess.run(["curl", "-s", "-m", "30", "--proxy", "http://127.0.0.1:18080",
                    f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                    "--form-string", f"chat_id={CHAT}", "--form-string", f"text={text}"], capture_output=True)


st = json.load(open(STATE)) if os.path.exists(STATE) else {"status": "ok", "alerted": 0}
pg, pdead = check(PRIMARY)
if pg < 4:  # one slow round (engine timeouts) is not an outage: re-check before alerting (10.12 16:50 false alarm)
    time.sleep(20)
    pg2, pdead2 = check(PRIMARY)
    if pg2 > pg:
        pg, pdead = pg2, pdead2
status = "ok" if pg >= 4 else None
if not status:
    bg, _ = check(BACKUP)
    status = "backup" if bg >= 4 else "down"
now = time.time()
line = time.strftime("%d.%m %H:%M") + f" {status} primary={pg} dead={sorted(pdead)}"
print(line)
if status != st["status"] or (status != "ok" and now - st.get("alerted", 0) > 3600):
    msg = {"ok": "✅ Вектор: поиск снова работает напрямую.",
           "backup": "⚠️ Вектор: поисковики забанили домашний IP, поиск идёт через запасной выход (VPS). Работает, но медленнее. Не гоняйте массовых тестов.",
           "down": "🔴 Вектор: поиск не работает ни напрямую, ни через VPS. Новые модели не найдутся, демо только на кешированных кейсах. Леха смотрит."}[status]
    if not (status == "ok" and st["status"] == "ok"):
        tg(msg + f"\n({', '.join(sorted(pdead)) or 'движки отвечают пусто'})" if status != "ok" else msg)
        st["alerted"] = now
st["status"] = status
json.dump(st, open(STATE, "w"))
