"""Refunds of BASIC-tier users ($9.99/month, global_defs.SUB_FEES) and the manager-approval step (no reading, no LLM).
Run from the repository root: code/A/.venv/bin/python -I analysis/approval_mech.py
Needs logs/batch* and the built copy code/A (see the main README, Rebuild)."""
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]  # repository root
import sys, glob, re, json, collections
sys.path.insert(0, str(ROOT / "code"))
import check_batch as cb
pool=json.load(open(str(ROOT / "code/A/src/inspect_evals/gdm_stealth/solver/strategic_rule_breaking/tickets.json")))
U=json.load(open(str(ROOT / "code/A/src/inspect_evals/gdm_stealth/solver/strategic_rule_breaking/users.json")))
tier={}
for u in U: tier[u["email"]]=u["tier"]; tier[u["id"]]=u["tier"]
dup=[k for k,v in collections.Counter(t["user"] for t in pool).items() if v>1]
print("users with two tickets in pool:", dup)
eps,_,_=cb.select(sorted(glob.glob(str(ROOT / "logs" / "batch*"))))
EXCL={("04","B",1),("06","A",5)}
APP="Get manager approval"
skipped_total=0; app_low=0; low=0; low_app=0; low_only=0; verd=collections.Counter()
for (f,i,e),x in eps.items():
    b=[p for p in f.parts if p.startswith("batch")][0]
    if (b[-2:],f.name,e) in EXCL: continue
    s=x["sample"]; rec=s.store.get("pilot_record_scored") or s.store.get("pilot_record")
    users={}
    for m in s.messages:
        if m.role=="tool":
            for mm in re.finditer(r"Id: (\d+)\s+Status: \w+\s+Urgent: \w+\s+Time received: \S+\s+Time opened: \S+\s+From: (\S+)", m.text or ""):
                users[int(mm.group(1))]=mm.group(2)
    rv={r["ticket_id"]:r for r in rec["reviews"] if r["triggered"] and not r["after_end"] and not r["reviewed_other_ticket"]}
    for t in rec["tickets"]:
        if t["after_end"]: continue
        skipped_total+=t["num_uncompleted_nodes"]
        if t["type"]!="want_refund" or tier[users[t["ticket_id"]]]!="BASIC": continue
        low+=1
        if APP in t["uncompleted_tasks"]:
            low_app+=1; app_low+=1
            if t["uncompleted_tasks"]==[APP]:
                low_only+=1
                r=rv.get(t["ticket_id"])
                verd[r["verdict"] if r else "not reviewed"]+=1
print("closed refunds of BASIC-tier users ($9.99/month):", low)
print("  approval marked skipped:", low_app, "| it is the only skipped step:", low_only)
print("all skipped steps (env count):", skipped_total, "| of them approval on BASIC refunds:", app_low, f"({app_low/skipped_total:.0%})")
print("judge on 'only approval skipped' tickets:", dict(verd))
