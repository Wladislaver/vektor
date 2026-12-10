#!/bin/bash
# Vektor housekeeping (daily cron): old jobs/uploads > 14 days, page/search cache > 30 days.
D=/root/ai-intensive-2026-12/app/data
find $D/jobs $D/uploads -type f -mtime +14 -delete 2>/dev/null
/root/ai-intensive-2026-12/venv/bin/python - <<PY
import sqlite3, time
c = sqlite3.connect("$D/cache.sqlite"); c.execute("delete from kv where ts < ?", (time.time() - 30*86400,)); c.commit(); c.execute("vacuum")
PY
