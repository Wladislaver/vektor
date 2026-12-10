import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)


def _load_env():
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_env()

YANDEX_API_KEY = os.environ.get("YANDEX_API_KEY", "")
YANDEX_FOLDER_ID = os.environ.get("YANDEX_FOLDER_ID", "")
FIRECRAWL_API_KEY = os.environ.get("FIRECRAWL_API_KEY", "")
# model for extraction: yandexgpt (Pro) or yandexgpt-lite
YANDEX_MODEL = os.environ.get("YANDEX_MODEL", "yandexgpt")
# search backend: "firecrawl" (works now) or "yandex" (needs role search-api.webSearch.user)
SEARCH_BACKEND = os.environ.get("SEARCH_BACKEND", "searxng")

# whitelist of sources, rank: lower = more trusted
SOURCES = [
    # (domain substring, rank, label)
    ("pantum.ru", 1, "производитель"),
    ("kyoceradocumentsolutions.ru", 1, "производитель"),
    ("kyocera", 1, "производитель"),
    ("hp.com", 1, "производитель"),
    ("katusha-it.ru", 1, "производитель"),
    ("katusha", 1, "производитель"),
    ("canon.ru", 1, "производитель"),
    ("xerox.ru", 1, "производитель"),
    ("brother.ru", 1, "производитель"),
    ("ricoh.ru", 1, "производитель"),
    ("sindoh", 1, "производитель"),
    ("bulat", 1, "производитель"),
    ("lenovo.com", 1, "производитель"),
    ("citilink.ru", 3, "магазин"),
    # dns-shop.ru, onlinetrade.ru: hard anti-bot (403 / captcha) from V100, excluded 09.12
    ("nix.ru", 3, "магазин"),
    ("kns.ru", 3, "магазин"),
    ("market.yandex.ru", 3, "магазин"),
    ("regard.ru", 3, "магазин"),
    ("vseinstrumenti.ru", 3, "магазин"),
    ("komus.ru", 3, "магазин"),
]
SHOP_SITES = ["citilink.ru", "nix.ru", "regard.ru", "komus.ru"]
BANNED = ["avito", "reddit", "twitter", "x.com", "vk.com", "youtube", "otzovik", "irecommend", "forum"]

# Russian manufacturers (registry of Russian industrial products, GISP). Curated for demo,
# extend after manual check on gisp.gov.ru.
RU_BRANDS = ["катюша", "katusha", "булат", "bulat", "rikor", "аквариус", "aquarius", "icl", "yadro"]
