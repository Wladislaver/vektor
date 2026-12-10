# Замер скорости и качества моделей ИИ на эталоне.
"""Bench LLM backends on the same cached pages: time, rows confirmed, verdicts. Usage:
   LLM_BACKEND=ollama OLLAMA_MODEL=gemma4:e4b python -m tools.bench  (from app/)"""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from equiv import llm, pipeline, config

MODELS = ["Катюша M348", "Pantum M7310DW", "Brother MFC-L6900DW", "HP LaserJet MFP M428fdw"]
reqs = json.load(open(config.DATA / "mfu_parsed.json"))["requirements"]
tag = os.environ.get("LLM_BACKEND", "ollama") + ":" + (os.environ.get("OLLAMA_MODEL", "") if os.environ.get("LLM_BACKEND", "ollama") == "ollama" else config.YANDEX_MODEL)
if os.environ.get("BENCH_CHOICE"):  # any llm.CHOICES key, e.g. cloudru-gigachat4
    llm.use(os.environ["BENCH_CHOICE"])
    tag = llm.BACKEND + ":" + llm.TAG
out = {"backend": tag, "models": {}}
t0 = time.time()
for m in MODELS:
    t = time.time()
    r = pipeline.check_model(m, reqs, [])
    out["models"][m] = {"sec": round(time.time() - t), "summary": r["summary"],
                        "verdicts": {v["req_id"]: [v["status"], v.get("found", "")] for v in r["verdicts"]}}
    print(tag, m, out["models"][m]["sec"], r["summary"], flush=True)
out["total_sec"] = round(time.time() - t0)
out["tokens"] = llm.TOKENS
(config.DATA / "bench").mkdir(exist_ok=True)
json.dump(out, open(config.DATA / "bench" / (tag.replace(":", "_").replace("/", "_") + ".json"), "w"), ensure_ascii=False, indent=1)
print("TOTAL", out["total_sec"], "tokens", llm.TOKENS)
