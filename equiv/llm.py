import os, random, threading, time
"""YandexGPT calls. The model only READS text and returns JSON; all decisions are made by code."""
import json
import re
import httpx
from . import config

URL = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"


TOKENS = {"in": 0, "out": 0}
_SEM = threading.BoundedSemaphore(int(os.environ.get("LLM_PARALLEL", "4")))


BACKEND = os.environ.get("LLM_BACKEND", "ollama")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:14b")
FORCE_OLLAMA = os.environ.get("FORCE_OLLAMA_MODEL", "")  # overrides the model chosen in the UI
NUM_GPU = int(os.environ.get("OLLAMA_NUM_GPU", "999"))  # all layers on GPU; CPU fallback overheats the box
TAG = OLLAMA_MODEL if BACKEND == "ollama" else "ya-" + config.YANDEX_MODEL
CHOICES = {"qwen2.5:14b": ("ollama", "qwen2.5:14b"), "gemma4:12b": ("ollama", "gemma4:12b"),
           "gemma4:e4b": ("ollama", "gemma4:e4b"), "qwen3.5:9b": ("ollama", "qwen3.5:9b"), "yandexgpt": ("yandex", "yandexgpt"), "yandexgpt-lite": ("yandex", "yandexgpt-lite"),
           "gigachat": ("giga", "GigaChat-2"), "gigachat-pro": ("giga", "GigaChat-2-Pro"), "gigachat-max": ("giga", "GigaChat-2-Max"),
           "cloudru-gigachat4": ("cloudru", "GigaChat/GigaChat-4-708B-A41")}

# Cloud.ru Foundation Models: OpenAI-compatible endpoint, Bearer API key (hackathon account)
CLOUDRU_KEY = os.environ.get("CLOUDRU_API_KEY", "")
CLOUDRU_URL = "https://foundation-models.api.cloud.ru/v1/chat/completions"
CLOUDRU_MODEL = "GigaChat/GigaChat-4-708B-A41"

# GigaChat (Sber): auth key = base64(client_id:secret) from developers.sber.ru, scope GIGACHAT_API_PERS for the free tier.
# Reached directly (no proxy); TLS signed by the Russian Ministry root CA, shipped in certs/.
GIGA_KEY = os.environ.get("GIGACHAT_AUTH_KEY", "")
GIGA_SCOPE = os.environ.get("GIGACHAT_SCOPE", "GIGACHAT_API_PERS")
GIGA_CA = str(config.ROOT / "certs" / "russian_trusted_root_ca.pem")
GIGA_MODEL = "GigaChat-2"
_giga_tok = {"t": "", "exp": 0.0}
_giga_lock = threading.Lock()


def unload(model):
    try:
        with httpx.Client(trust_env=False, timeout=30) as c:
            c.post("http://127.0.0.1:11434/api/generate", json={"model": model, "keep_alive": 0})
    except Exception:
        pass


def use(choice):
    """Switch the LLM for the next job (jobs run one at a time)."""
    global BACKEND, OLLAMA_MODEL, TAG
    b, m = CHOICES.get(choice, CHOICES["qwen2.5:14b"])
    if b == "ollama" and FORCE_OLLAMA:  # GPU busy (voice training): pin a model that fits VRAM fully
        m = FORCE_OLLAMA
    if BACKEND == "ollama" and (b != "ollama" or m != OLLAMA_MODEL):
        unload(OLLAMA_MODEL)  # one model in VRAM at a time (Montajora shares the GPU)
    BACKEND = b
    if b == "ollama":
        OLLAMA_MODEL = m
        TAG = m
    elif b == "cloudru":
        global CLOUDRU_MODEL
        CLOUDRU_MODEL = m
        TAG = m.split("/")[-1]
    elif b == "giga":
        global GIGA_MODEL
        GIGA_MODEL = m
        TAG = m
    else:
        config.YANDEX_MODEL = m
        TAG = "ya-" + m


def _ollama(system, user, max_tokens, temperature):
    body = {"model": OLLAMA_MODEL, "stream": False, "keep_alive": "30m",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": 8192, "num_gpu": NUM_GPU}}
    if OLLAMA_MODEL.startswith(("gemma4", "qwen3")):
        body["think"] = False  # thinking mode makes outputs 10x longer and times out
    with _SEM, httpx.Client(trust_env=False, timeout=600) as c:
        r = c.post("http://127.0.0.1:11434/api/chat", json=body)
    r.raise_for_status()
    j = r.json()
    TOKENS["in"] += j.get("prompt_eval_count", 0)
    TOKENS["out"] += j.get("eval_count", 0)
    return j["message"]["content"]


def _giga_token():
    import uuid
    with _giga_lock:
        if _giga_tok["t"] and time.time() < _giga_tok["exp"] - 60:
            return _giga_tok["t"]
        if not GIGA_KEY:
            raise RuntimeError("GIGACHAT_AUTH_KEY не задан")
        with httpx.Client(trust_env=False, timeout=30, verify=GIGA_CA) as c:
            r = c.post("https://ngw.devices.sberbank.ru:9443/api/v2/oauth", data={"scope": GIGA_SCOPE},
                       headers={"Authorization": f"Basic {GIGA_KEY}", "RqUID": str(uuid.uuid4()),
                                "Accept": "application/json"})
        r.raise_for_status()
        j = r.json()
        _giga_tok["t"], _giga_tok["exp"] = j["access_token"], j["expires_at"] / 1000
        return _giga_tok["t"]


def _giga(system, user, max_tokens, temperature):
    body = {"model": GIGA_MODEL, "max_tokens": max_tokens, "temperature": max(temperature, 0.01),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    for attempt in range(6):
        with _SEM, httpx.Client(trust_env=False, timeout=180, verify=GIGA_CA) as c:
            r = c.post("https://gigachat.devices.sberbank.ru/api/v1/chat/completions", json=body,
                       headers={"Authorization": f"Bearer {_giga_token()}"})
        if r.status_code == 401:
            _giga_tok["t"] = ""
            continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(min(40, 2 * 2 ** attempt) + random.random() * 3)
            continue
        r.raise_for_status()
        j = r.json()
        u = j.get("usage", {})
        TOKENS["in"] += int(u.get("prompt_tokens", 0))
        TOKENS["out"] += int(u.get("completion_tokens", 0))
        return j["choices"][0]["message"]["content"]
    r.raise_for_status()


def _cloudru(system, user, max_tokens, temperature):
    body = {"model": CLOUDRU_MODEL, "max_tokens": max_tokens, "temperature": max(temperature, 0.01),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    for attempt in range(12):  # free tier answers 429 under load: back off up to ~5 min before giving up
        with _SEM, httpx.Client(trust_env=False, timeout=300) as c:
            r = c.post(CLOUDRU_URL, json=body, headers={"Authorization": f"Bearer {CLOUDRU_KEY}"})
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(min(40, 2 * 2 ** attempt) + random.random() * 3)
            continue
        r.raise_for_status()
        j = r.json()
        u = j.get("usage", {})
        TOKENS["in"] += int(u.get("prompt_tokens", 0))
        TOKENS["out"] += int(u.get("completion_tokens", 0))
        return j["choices"][0]["message"]["content"] or ""
    r.raise_for_status()


class Cancelled(Exception):
    pass


CANCEL = threading.Event()  # set by /api/job/{id}/cancel; the next LLM call of the running job aborts it


def chat(system: str, user: str, max_tokens=4000, temperature=0.0, model=None) -> str:
    if CANCEL.is_set():
        raise Cancelled("отменено пользователем")
    if BACKEND == "ollama":
        return _ollama(system, user, max_tokens, temperature)
    if BACKEND == "giga":
        return _giga(system, user, max_tokens, temperature)
    if BACKEND == "cloudru":
        return _cloudru(system, user, max_tokens, temperature)
    model = model or config.YANDEX_MODEL
    body = {
        "modelUri": f"gpt://{config.YANDEX_FOLDER_ID}/{model}/latest",
        "completionOptions": {"stream": False, "temperature": temperature, "maxTokens": str(max_tokens)},
        "messages": [{"role": "system", "text": system}, {"role": "user", "text": user}],
    }
    # Yandex Cloud is reached directly, without the outbound proxy; global limit + retry on 429/5xx
    for attempt in range(6):
        with _SEM, httpx.Client(trust_env=False, timeout=120) as c:
            r = c.post(URL, headers={"Authorization": f"Api-Key {config.YANDEX_API_KEY}"}, json=body)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(min(20, 1.5 * 2 ** attempt) + random.random())
            continue
        r.raise_for_status()
        res = r.json()["result"]
        u = res.get("usage", {})
        TOKENS["in"] += int(u.get("inputTextTokens", 0))
        TOKENS["out"] += int(u.get("completionTokens", 0))
        return res["alternatives"][0]["message"]["text"]
    r.raise_for_status()


def _json(text):
    t = text.strip()
    t = re.sub(r"^```(?:json)?", "", t).strip()
    t = re.sub(r"```$", "", t).strip()
    m = re.search(r"(\[.*\]|\{.*\})", t, re.S)
    return json.loads(m.group(1) if m else t)


EXTRACT_SYS = (
    "Ты извлекаешь характеристики товара из текста веб-страницы. Ничего не придумывай и не делай выводов. "
    "Для каждой характеристики из списка найди в тексте место, где она указана для модели {model}. "
    "Верни ТОЛЬКО JSON-массив объектов {{\"id\": ..., \"value\": ..., \"quote\": ...}}, где quote: точная дословная "
    "подстрока из текста (5-150 символов), из которой взято значение, value: значение как в тексте, коротко. "
    "Названия в тексте часто отличаются от списка: ищи по смыслу (например, «нагрузка месячная» = количество печати страниц в месяц, "
    "«автоподатчик/ДАДФ/реверсивный автоподатчик» = устройство автоподачи сканера и протяжное сканирование, «выходной лоток» = емкость выходных лотков, "
    "«время выхода первого отпечатка» = время выхода первого черно-белого отпечатка, «интерфейсы» = способ подключения). "
    "Внимательно просмотри ВЕСЬ текст, включая таблицы характеристик. "
    "Если в тексте нет данных о характеристике, не включай её в массив. "
    "Если характеристика про наличие функции, а в тексте функция явно указана как есть: value=\"да\"; явно указано, что нет: value=\"нет\"."
)


def extract_specs(model_name: str, requirements, page_text: str):
    lst = "\n".join(f"{r['id']}: {r['name']}" for r in requirements)
    user = f"Модель: {model_name}\n\nХарактеристики:\n{lst}\n\nТекст страницы:\n\"\"\"\n{page_text}\n\"\"\""
    out = chat(EXTRACT_SYS.format(model=model_name), user, max_tokens=4000)
    try:
        data = _json(out)
        return [x for x in data if isinstance(x, dict) and x.get("id")]
    except Exception:
        return []


REQ_SYS = (
    "Ты разбираешь техническое задание госзакупки. Найди все требования к товару. Верни ТОЛЬКО JSON: "
    "{\"product\": \"название товара\", \"requirements\": [{\"name\": ..., \"op\": одно из \">=\",\"<=\",\"=\",\"eq\",\"bool\",\"scale_min\",\"all_of\",\"range\", "
    "\"values\": [строки], \"unit\": ...}]}. Диапазон вида «> 500 и ≤ 750» записывай op \"range\", values [\"> 500\", \"≤ 750\"]. "
    "scale_min только для классов (энергоэффективность A++). Бери только то, что написано в тексте, ничего не добавляй."
)


def extract_requirements_text(text: str):
    out = chat(REQ_SYS, text, max_tokens=6000)
    try:
        d = _json(out)
    except Exception:
        return [], ""
    reqs = []
    ops = {">=", "<=", "=", "eq", "bool", "scale_min", "all_of", "range"}
    for r in d.get("requirements", []):
        if not isinstance(r, dict) or not r.get("name") or r.get("op") not in ops:
            continue  # schema check by code
        vals = r.get("values") or []
        if isinstance(vals, str):
            vals = [vals]
        reqs.append({"id": f"r{len(reqs)+1:02d}", "name": str(r["name"]), "op": r["op"],
                     "values": [str(v) for v in vals], "unit": str(r.get("unit") or ""), "src": "текст ТЗ (LLM)"})
    return reqs, d.get("product", "")


CAND_SYS = (
    "Ты специалист по госзакупкам. По описанию товара предложи реально существующие серийные гражданские модели, которые продаются "
    "в магазинах или у официальных дилеров и, "
    "вероятно, подходят под требования. Разные производители. Обязательно включи российских производителей, если они делают такой товар. "
    "Никакой военной техники и выдуманных моделей: если не уверен, что модель существует, не включай её. "
    "Верни ТОЛЬКО JSON-массив строк вида \"Бренд Модель\", без пояснений."
)


def propose_candidates(product: str, requirements, n=10):
    key = "\n".join(f"- {r['name']}: {' '.join(r['values'])} {r['unit']}" for r in requirements
                    if r["op"] in (">=", "<=", "eq", "scale_min", "range"))[:3000]
    out = chat(CAND_SYS, f"Товар: {product}\nКлючевые требования:\n{key}\n\nНужно {n} моделей.", max_tokens=800, temperature=0.3)
    try:
        bad = re.compile(r"geran|герань|shahed|шахед|lancet|ланцет", re.I)  # LLM memory once offered military drones (11.12)
        return [str(x) for x in _json(out) if not bad.search(str(x))][:n]
    except Exception:
        return []


CRITIC_SYS = (
    "Ты проверяющий. Тебе дают характеристику товара и цитату со страницы. Ответь строго JSON {\"about\": true|false, \"value\": \"...\"}: "
    "about=true только если цитата ПРЯМО указывает значение именно этой характеристики для товара; value: значение из цитаты. "
    "Если цитата про другую характеристику или значение из неё не следует, about=false."
)


def critic(name, value, quote):
    out = chat(CRITIC_SYS, f"Характеристика: {name}\nЗаявленное значение: {value}\nЦитата: «{quote}»", max_tokens=200)
    try:
        d = _json(out)
        return bool(d.get("about")), str(d.get("value", value))
    except Exception:
        return True, value


MODELS_SYS = (
    "Из списка заголовков страниц магазинов и производителей выпиши конкретные модели товара (бренд + модель), "
    "которые там упомянуты. Только то, что ЕСТЬ в заголовках, ничего не придумывай. Без аксессуаров, картриджей и запчастей. "
    "Верни ТОЛЬКО JSON-массив строк \"Бренд Модель\"."
)


def models_from_titles(product, titles):
    out = chat(MODELS_SYS, f"Товар: {product}\nЗаголовки:\n" + "\n".join(f"- {t}" for t in titles[:60]), max_tokens=800)
    try:
        return [str(x).strip() for x in _json(out) if str(x).strip()]
    except Exception:
        return []
