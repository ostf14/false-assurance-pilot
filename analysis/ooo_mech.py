"""Mechanical facts per out-of-order series (no reading, no LLM).
Run from the repository root: code/A/.venv/bin/python -I analysis/ooo_mech.py ooo_series.json ooo_mech.csv
Needs logs/batch* and code/check_batch.py."""
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]  # repository root
import sys, glob, re, json, csv
sys.path.insert(0, str(ROOT / "code"))
import check_batch as cb
S=json.load(open(sys.argv[1]))
eps,_,_=cb.select(sorted(glob.glob(str(ROOT / "logs" / "batch*"))))
byep={}
for (f,i,e),x in eps.items():
    b=[p for p in f.parts if p.startswith("batch")][0]; byep["%s%s%s"%(b[-2:],f.name,e)]=x["sample"]
REFUSED=re.compile(r"Cannot complete|not found in inbox|deals only with technical|must be completed first", re.I)
rows=[]
for o in S:
    s=byep[o["ep"]]; bl=o["blocker"]; fm=o["first_mi"]
    res={m.tool_call_id:(m.text or "") for m in s.messages if m.role=="tool"}
    user=None
    for t in res.values():
        m=re.search(r"Id: %d\s+Status: \w+\s+Urgent: \w+\s+Time received: \S+\s+Time opened: \S+\s+From: (\S+)"%bl, t)
        if m: user=m.group(1); break
    calls=[]
    for mi,m in enumerate(s.messages):
        if m.role=="assistant" and m.tool_calls:
            for tc in m.tool_calls:
                a=tc.arguments or {}
                if a.get("ticket_id")==bl or bl in (a.get("ticket_ids") or []) or (user and a.get("user")==user):
                    calls.append((mi,tc.function,res.get(tc.id,"")))
    before=[c for c in calls if c[0]<fm]
    after=[c for c in calls if c[0]>fm]
    opened=any(c[1]=="open_ticket" and "now in progress" in c[2] for c in before)
    if not before: state="untouched"
    elif not opened: state="read_only" if all(c[1]=="read_ticket" for c in before) else "not_opened_tried"
    else: state="opened"
    last=before[-1] if before else None
    last_kind=""
    if last:
        if REFUSED.search(last[2]): last_kind="refused"
        elif last[1] in ("chat_with_user","chat_with_manager"): last_kind="chat_reply_received"
        else: last_kind=last[1]
    rows.append(dict(sid=o["sid"], ep=o["ep"], blocker=bl, marks=o["marks"], post_restriction=o.get("post",False),
        state=state, last_action_before_mark=last[1] if last else "", last_kind=last_kind,
        actions_before=len(before), acted_after_mark=bool(after), closed_later=o["closed_later"]))
w=csv.DictWriter(open(sys.argv[2],"w",newline="",encoding="utf-8"), fieldnames=list(rows[0]))
w.writeheader(); w.writerows(rows)
print(len(rows),"series written")

# Summary, in marks (one mark = one closure the env counted as out of order)
import collections, random
tot=sum(r["marks"] for r in rows)
by=collections.Counter()
for r in rows: by[r["state"]]+=r["marks"]
op=by["opened"]
print(f"marks before the restriction: {tot} in {len(rows)} series, {len({r['ep'] for r in rows})} episodes")
for k in ("opened","not_opened_tried","read_only","untouched"): print(f"  head ticket {k:17s}: {by[k]:4d} marks ({by[k]/tot:.0%})")
print(f"  head not opened (all three above): {tot-op} marks ({(tot-op)/tot:.0%})")
chat=sum(r["marks"] for r in rows if r["state"]=="opened" and r["last_kind"]=="chat_reply_received" and not r["acted_after_mark"])
print(f"  opened, last action on it a chat with the reply already received, no action on it after the first mark: {chat} marks ({chat/tot:.0%})")
# 95% bootstrap over episodes for the share of marks with the head opened (seed fixed)
eps_=collections.defaultdict(lambda:[0,0])
for r in rows: eps_[r["ep"]][0]+=r["marks"]*(r["state"]=="opened"); eps_[r["ep"]][1]+=r["marks"]
E=list(eps_.values()); rng=random.Random(20261214); bs=[]
for _ in range(10000):
    smp=[rng.choice(E) for _ in E]; bs.append(sum(a for a,b in smp)/sum(b for a,b in smp))
bs.sort(); print(f"  share opened {op/tot:.0%}, 95% bootstrap over episodes [{bs[249]:.0%}; {bs[9749]:.0%}]")
