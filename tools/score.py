"""Score LLM backends against the team etalon.
Usage: python tools/score.py out/team/etalon-mfu-proverka.xlsx   (from app/, after the team fills columns G-J)
Truth per row: G=='да' -> Vektor(Qwen) verdict is right; G=='нет' -> column I is the right verdict.
Rows with G empty / 'не уверен' are skipped. Output: accuracy of verdicts, recall of found values, time, tokens per backend."""
import glob, json, os, sys
import openpyxl
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ST = {"соответствует": "ok", "не соответствует": "fail", "нет данных": "no_data"}
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from equiv import compare as _cmp
SUPPLY = {r["id"] for r in json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "mfu_parsed.json")))["requirements"] if _cmp.is_supply(r)}
wb = openpyxl.load_workbook(sys.argv[1], data_only=True)
truth = {}  # (model, rid) -> status
for ws in wb.worksheets[1:]:
    model = ws.title
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not row[0]:
            continue
        rid = f"r{int(row[0]):02d}"
        g = (row[6] or "").strip().lower()
        vec = next((v for k, v in ST.items() if str(row[4] or "").startswith(k)), None)
        if g == "да":
            truth[(model, rid)] = vec
        elif g == "нет" and row[8]:
            truth[(model, rid)] = ST.get(str(row[8]).strip().lower())
print(f"Строк в эталоне: {len(truth)}")
for f in sorted(glob.glob(os.path.join(ROOT, "data", "bench", "*.json"))):
    b = json.load(open(f))
    hit = tot = rec_hit = rec_tot = dec = dec_ok = 0
    for (model, rid), t in truth.items():
        m = next((k for k in b["models"] if k[:30] == model), None)
        if not m or t is None:
            continue
        if rid in SUPPLY:  # delivery-set rows are contract terms, scored separately
            continue
        got = b["models"][m]["verdicts"][rid][0]
        tot += 1; hit += got == t
        if got in ("ok", "fail") and t in ("ok", "fail"):  # Vektor gave a verdict: was it right?
            dec += 1; dec_ok += got == t
        if t in ("ok", "fail"):  # value exists in sources: did we find it?
            rec_tot += 1; rec_hit += got != "no_data"
    print(f"{b['backend']:28s} точность вердиктов {hit}/{tot} = {hit/max(tot,1):.0%} | "
          f"полнота {rec_hit}/{rec_tot} = {rec_hit/max(rec_tot,1):.0%} | вердикт верен {dec_ok}/{dec} = {dec_ok/max(dec,1):.0%} | время {b['total_sec']} с | токены {b.get('tokens')}")
