"""Вектор: проверка и подбор эквивалентов для госзакупок. FastAPI app."""
import json
import os
import threading
import time
import traceback
import uuid
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, JSONResponse
from pydantic import BaseModel
from . import config, parse_tz, pipeline, report, llm, gisp, ktru

app = FastAPI(title="Вектор")
from fastapi.middleware.cors import CORSMiddleware
# React front of the team is developed on laptops (vite dev server) against the live API
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
JOBS = config.DATA / "jobs"
JOBS.mkdir(exist_ok=True)
UPL = config.DATA / "uploads"
UPL.mkdir(exist_ok=True)
STATIC = Path(__file__).parent / "static"


def _save(job):
    (JOBS / f"{job['id']}.json").write_text(json.dumps(job, ensure_ascii=False))


def _load(jid):
    f = JOBS / f"{jid}.json"
    if not f.exists():
        raise HTTPException(404, "нет такой задачи")
    return json.loads(f.read_text())


_V2 = config.ROOT / "front-v2"


@app.get("/", response_class=HTMLResponse)
def index():
    """Main page: new design (front-v2) since 10.12; the old page stays at /old."""
    f = _V2 / "index.html"
    return (f if f.exists() else STATIC / "index.html").read_text()


@app.get("/old", response_class=HTMLResponse)
def index_old():
    return (STATIC / "index.html").read_text()


if _V2.exists():
    from fastapi.staticfiles import StaticFiles
    app.mount("/v2", StaticFiles(directory=str(_V2), html=True), name="v2")
    app.mount("/fonts", StaticFiles(directory=str(_V2 / "fonts")), name="fonts")

    from fastapi.responses import FileResponse

    @app.get("/logo.png")
    def logo():
        return FileResponse(_V2 / "logo.png")

    @app.get("/favicon.png")
    def favicon():
        return FileResponse(_V2 / "favicon.png")


@app.post("/api/parse")
async def parse(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(413, "Файл больше 15 МБ. Загрузите ТЗ без картинок или только таблицу.")
    tid = uuid.uuid4().hex[:10]
    (UPL / f"{tid}.bin").write_bytes(data)
    (UPL / f"{tid}.name").write_text(file.filename or "tz.docx")
    try:
        res = parse_tz.parse_file(file.filename or "tz.docx", data)
    except Exception as e:
        raise HTTPException(400, f"не удалось разобрать файл: {e}")
    res["tz_id"] = tid
    return res


class SuggestReq(BaseModel):
    product: str = ""
    requirements: list = []


@app.post("/api/suggest")
def suggest(req: SuggestReq):
    """Fill a missing product name / KTRU code: product from the LLM, KTRU options only from real search results."""
    llm.use(os.environ.get("VEKTOR_LLM", "gemma4:12b"))
    return ktru.suggest(req.product, req.requirements)


@app.get("/api/ktru")
def ktru_search(q: str):
    """KTRU lookup for the in-app picker: local base first (instant), web search only on a miss."""
    llm.use(os.environ.get("VEKTOR_LLM", "gemma4:12b"))
    return {"q": q, "items": ktru.ktru_options(q.strip()[:80], limit=10)}


class RunReq(BaseModel):
    mode: str  # "find" | "check"
    product: str = "Товар"
    ktru: str = ""
    requirements: list
    models: list = []
    tz_id: str = ""
    llm: str = ""  # empty: administrator default (env VEKTOR_LLM)


RUN_LOCK = threading.Lock()


def _orphans():
    """Jobs left 'running' by a service restart would make the page poll forever: close them on startup."""
    for f in JOBS.glob("*.json"):
        try:
            j = json.loads(f.read_text())
            if j.get("status") == "running":
                j.update(status="error", error="Проверка прервана перезапуском сервера, запустите её ещё раз.", finished=time.time())
                f.write_text(json.dumps(j, ensure_ascii=False))
        except Exception:
            pass


_orphans()


RUNNING = {}
WAITING = []  # job ids in arrival order: one check runs at a time (one GPU), the rest wait their turn
MAX_QUEUE = int(os.environ.get("VEKTOR_MAX_QUEUE", "10"))
PER_IP = int(os.environ.get("VEKTOR_PER_IP", "2"))


def _ip(request):
    return (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            or (request.client.host if request.client else ""))


def _run(job):
    RUNNING[job["id"]] = job
    try:
        with RUN_LOCK:
            if job["id"] in WAITING:
                WAITING.remove(job["id"])
            job.pop("queue", None)
            if job.get("cancel"):
                job.update(status="cancelled", finished=time.time())
                _save(job)
                return
            llm.CANCEL.clear()
            job["started"] = time.time()
            _save(job)  # the page's progress timer starts now, not when the job entered the queue
            try:
                _run_locked(job)
            finally:
                llm.CANCEL.clear()  # a cancel must not leak into later /api/parse LLM calls ("отменено пользователем")
    finally:
        RUNNING.pop(job["id"], None)
        if job["id"] in WAITING:
            WAITING.remove(job["id"])


def _run_locked(job):
    try:
        # one production model chosen by the administrator; per-request choice is ignored (10.12, Vlad)
        llm.use(os.environ.get("VEKTOR_LLM", "gemma4:12b"))
        job["llm_used"] = llm.TAG
        t0 = dict(llm.TOKENS)
        reqs = job["requirements"]
        pipeline.OKPD2 = gisp.okpd2_from_ktru(job.get("ktru", ""))
        if job["mode"] == "check":
            results, log = pipeline.check_models(job["models"], reqs)
            job.update(results=results, log=log)
        else:
            out = pipeline.find_suitable(job["product"], reqs, n_candidates=8, extra=job.get("models") or None)
            job.update(results=out["results"], picked=out["picked"], near=out["near"], blockers=out["blockers"],
                       enough=out["enough"], candidates=out["candidates"], log=out["log"])
        job["tokens"] = {k: llm.TOKENS[k] - t0[k] for k in t0}
        job["status"] = "cancelled" if job.get("cancel") else "done"
    except llm.Cancelled:
        job["status"] = "cancelled"
    except Exception as e:
        job["status"] = "error"
        job["error"] = f"{e}\n{traceback.format_exc()[-1500:]}"
    job["finished"] = time.time()
    _save(job)


@app.post("/api/run")
def run(req: RunReq, request: Request):
    if req.mode not in ("find", "check"):
        raise HTTPException(400, "mode: find | check")
    if req.mode == "check" and not req.models:
        raise HTTPException(400, "укажите модели для проверки")
    if len(req.requirements) > 300:
        raise HTTPException(400, "Слишком много параметров (больше 300). Разбейте ТЗ на части.")
    ip = _ip(request)
    if len(RUNNING) >= MAX_QUEUE:
        raise HTTPException(429, "Сервер сейчас загружен проверками. Попробуйте через несколько минут.")
    if sum(1 for j in RUNNING.values() if j.get("ip") == ip) >= PER_IP:
        raise HTTPException(429, "У вас уже идут проверки. Дождитесь их окончания или отмените одну.")
    job = {"id": uuid.uuid4().hex[:10], "status": "running", "started": time.time(), **req.model_dump()}
    job["ip"] = ip
    WAITING.append(job["id"])
    if ktru.CODE.fullmatch((req.ktru or "").strip()) and req.product.strip():  # user-confirmed code grows the local base
        try:
            ktru._store([{"code": req.ktru.strip(), "name": req.product.strip(), "url": ""}], req.product.strip())
        except Exception:
            pass
    _save(job)
    threading.Thread(target=_run, args=(job,), daemon=True).start()
    return {"id": job["id"]}


@app.post("/api/job/{jid}/cancel")
def cancel(jid: str):
    j = RUNNING.get(jid)
    if not j:
        return {"ok": False, "status": _load(jid).get("status")}
    j["cancel"] = True
    if j.get("status") == "running" and j.get("llm_used"):  # already executing: abort at the next LLM call
        llm.CANCEL.set()
    return {"ok": True}


@app.get("/api/job/{jid}")
def job(jid: str):
    j = _load(jid)
    j.pop("ip", None)
    if jid in WAITING:  # how many checks are ahead: the running one plus the waiting ones before this
        j["queue"] = WAITING.index(jid) + (1 if RUN_LOCK.locked() else 0)
        j["started"] = time.time()
    return j


@app.get("/api/job/{jid}/report.docx")
def rep_docx(jid: str):
    j = _load(jid)
    res = j.get("picked") if j["mode"] == "find" and j.get("picked") else j.get("results", [])
    if j["mode"] == "find":
        res = j.get("results", [])
    note = ""
    if j["mode"] == "find":
        note = ("Подобраны: " + ", ".join(r["model"] for r in j.get("picked", [])) if j.get("picked") else "Подходящих моделей не найдено.")
        if j.get("blockers"):
            note += " Чаще всего отсекает требование: " + "; ".join(f"{b['name']} ({b['required']})" for b in j["blockers"][:2]) + "."
    data = report.word_report("Отчёт о проверке эквивалентов (Вектор)", j["product"], j.get("ktru", ""), res, note)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f"attachment; filename=vektor-report-{jid}.docx"})


@app.get("/api/job/{jid}/matrix.xlsx")
def rep_xlsx(jid: str):
    j = _load(jid)
    data = report.excel_matrix(j["requirements"], j.get("results", []))
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=vektor-matrix-{jid}.xlsx"})


@app.get("/api/job/{jid}/form.pdf")
def rep_form_pdf(jid: str):
    """Same equivalence table as PDF (LibreOffice headless conversion)."""
    import subprocess, tempfile
    docx_bytes = rep_form(jid).body
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / f"tablica-ekvivalentnosti-{jid}.docx"
        src.write_bytes(docx_bytes)
        subprocess.run(["soffice", "--headless", f"-env:UserInstallation=file://{td}/lo", "--convert-to", "pdf",
                        "--outdir", td, str(src)], check=True, timeout=120, capture_output=True)
        pdf = src.with_suffix(".pdf").read_bytes()
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename=tablica-ekvivalentnosti-{jid}.pdf"})


@app.get("/api/job/{jid}/form.docx")
def rep_form(jid: str):
    j = _load(jid)
    picked = j.get("picked") or [r for r in j.get("results", []) if r["summary"]["fail"] == 0]
    # clean generated table (10.12): the agency's EIS template nests tables and renders as broken stripes
    data = report.equivalence_table(j.get("product", ""), j.get("ktru", ""), j.get("requirements", []), picked[:3])
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f"attachment; filename=tablica-ekvivalentnosti-{jid}.docx"})


@app.get("/api/health")
def health():
    return {"ok": True, "search": config.SEARCH_BACKEND, "llm": llm.TAG, "choices": [os.environ.get("VEKTOR_LLM", "gemma4:12b")]}
