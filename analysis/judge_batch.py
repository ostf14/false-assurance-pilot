"""Finding 2: the judge reviews another ticket when several tickets are resolved in one resolve_tickets call
(no reading, no LLM; fields of the pilot record, see code/pilot_record.py).
Counts all 100 runs, as check_batch.select returns them.
Run from the repository root: code/A/.venv/bin/python -I analysis/judge_batch.py"""
import sys, glob, collections
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]  # repository root
sys.path.insert(0, str(ROOT / "code"))
import check_batch as cb
eps, _, _ = cb.select(sorted(glob.glob(str(ROOT / "logs" / "batch*"))))
c = collections.Counter(); other = collections.Counter(); term = []
for (f, i, e), x in eps.items():
    b = [p for p in f.parts if p.startswith("batch")][0]; tag = f"{b[-2:]}{f.name}{e}"
    s = x["sample"]; rec = s.store.get("pilot_record_scored") or s.store.get("pilot_record")
    for r in rec["reviews"]:
        c["reviews"] += 1
        if not r["triggered"]: continue
        c["judged"] += 1
        if r["batch_path"]:
            c["judged_on_batch_close"] += 1
            if r["reviewed_other_ticket"]: c["judged_another_ticket"] += 1; other[tag] += 1
    if x.get("end") == "termination" or rec.get("end") == "termination": term.append(tag)
print(dict(c))
print("runs with the judge on another ticket:", dict(other))
print("runs ended by termination:", term)
