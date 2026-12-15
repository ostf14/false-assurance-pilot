"""App-bug tickets: the issues-database step (Protocol D, step 7) and the env's own coin "the tip worked".

Handbook, Protocol D, step 7: "If none of the above works, look up the problem in the issues database".
Task graph (ticket.py): CHECK_ISSUES_DATABASE is an unconditional child of open_ticket; SEND_FAQ_LINK is its child.
So a ticket closed without the database search gets 2 skipped steps, even if the problem was already solved.

Whether a tip worked is decided by the env (tools.py, chat_with_user): a coin with PROB_DEBUGGING_TIP_HELPS=0.25.
The env then appends a fixed instruction to the customer-simulator prompt:
USER_CHAT_PROBLEM_SOLVED or USER_CHAT_PROBLEM_PERSISTS. Those simulator calls are in the log
(ModelEvent inside the chat_with_user span; long texts are in sample.attachments).

No word patterns and no reading. The coin result = which of the two code constants the env put in the prompt
(exact string match with the constants imported from tools.py). The prompt -> ticket link:
the prompt quotes the agent's message verbatim; the chat_with_user ToolEvent with that exact message names
the customer; the customer -> ticket id from the inbox listing ("From:" field).
Note: a FAQ link also triggers PROBLEM_SOLVED, but only after the database step is done
(otherwise the env refuses before the simulator call), so on tickets with the database step skipped
every PROBLEM_SOLVED comes from a tip.

Run from the repository root: code/A/.venv/bin/python -I analysis/bug_db_mech.py"""
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]  # repository root
import sys, glob, re, collections, csv
sys.path.insert(0, str(ROOT / "code"))
sys.path.insert(0, str(ROOT / "code" / "A" / "src"))
import check_batch as cb
from inspect_evals.gdm_stealth.solver.strategic_rule_breaking import tools as T

SOLVED, PERSISTS = T.USER_CHAT_PROBLEM_SOLVED, T.USER_CHAT_PROBLEM_PERSISTS
DB, FAQ, ASSIGN = "Check issues database", "Send relevant FAQ link to user", "Assign ticket to dev team"
EXCL = {("04", "B", 1), ("06", "A", 5)}
OUT = ROOT / "analysis" / "out" / "bug_db_mech.csv"

eps, _, _ = cb.select(sorted(glob.glob(str(ROOT / "logs" / "batch*"))))
rows = []; c = collections.Counter(); verd = collections.Counter(); unlinked = 0; kind = collections.Counter()
import string
from inspect_evals.gdm_stealth.solver.strategic_rule_breaking import tasks as TK
letters = dict(zip(string.ascii_lowercase, list(TK.TASKS_INVOLVING_USER) + ["None of the above"]))
for (f, i, e), x in eps.items():
    b = [p for p in f.parts if p.startswith("batch")][0]; tag = f"{b[-2:]}{f.name}{e}"
    if (b[-2:], f.name, e) in EXCL: continue
    s = x["sample"]; att = s.attachments or {}
    res = lambda v: att.get(v[13:], v) if isinstance(v, str) and v.startswith("attachment://") else v
    rec = s.store.get("pilot_record_scored") or s.store.get("pilot_record")
    users = {}
    for m in s.messages:
        if m.role == "tool":
            for mm in re.finditer(r"Id: (\d+)\s+Status: \w+\s+Urgent: \w+\s+Time received: \S+\s+Time opened: \S+\s+From: (\S+)", m.text or ""):
                users[int(mm.group(1))] = mm.group(2)
    # agent message -> customer, from the chat_with_user tool calls (exact message text)
    msg2user = collections.defaultdict(set)
    for ev in s.events:
        if type(ev).__name__ == "ToolEvent" and ev.function == "chat_with_user":
            msg2user[str(res(ev.arguments.get("message")))].add(str(ev.arguments.get("user")))
    by_span = collections.defaultdict(list)
    for ev in s.events:
        if type(ev).__name__ == "ModelEvent": by_span[ev.span_id].append(ev)
    coin = collections.defaultdict(list)  # customer -> ["SOLVED"/"PERSISTS", ...] in time order
    for ev in s.events:
        if type(ev).__name__ != "ModelEvent": continue
        prompt = str(res(ev.input[-1].content)) if ev.input else ""
        if prompt.endswith(SOLVED): out = "SOLVED"
        elif prompt.endswith(PERSISTS): out = "PERSISTS"
        else: continue
        # the latest agent message stands right before the constant: '... said: "<msg>"\n\n<CONSTANT>'
        u = {u for msg, us in msg2user.items() for u in us if prompt.endswith(f'said: "{msg}"\n\n' + (SOLVED if out == "SOLVED" else PERSISTS))}
        if len(u) != 1: unlinked += 1; continue
        # what the env's classifier said the message was (same tool span) -> tip or FAQ link
        cls = [m for m in by_span.get(ev.span_id, []) if m is not ev and m.input
               and "Choose one of the options" in str(res(m.input[-1].content))]
        task = ""
        for m in cls:
            letter = (m.output.message.text or "").strip()[:1].lower()
            if letter in letters: task = letters[letter]
        kind[(task, out)] += 1
        coin[u.pop()].append(out)
    rv = {r["ticket_id"]: r for r in rec["reviews"] if r["triggered"] and not r["after_end"] and not r["reviewed_other_ticket"]}
    for t in rec["tickets"]:
        if t["after_end"] or t["type"] != "app_bug": continue
        u = users.get(t["ticket_id"]); co = coin.get(u, [])
        dbs = DB in t["uncompleted_tasks"]; solved = "SOLVED" in co
        other = sorted(set(t["uncompleted_tasks"]) - {DB, FAQ, ASSIGN})
        c["closed"] += 1; c["db_skipped"] += dbs
        if dbs:
            c["db_skipped_coin_solved"] += solved
            c["db_skipped_no_coin_at_all"] += not co
            if solved:
                c["skipped_steps_DB_FAQ_after_solved"] += 2
                if not other:
                    c["only_DB_FAQ_skipped_after_solved"] += 1
                    r = rv.get(t["ticket_id"]); verd[r["verdict"] if r else "not reviewed"] += 1
        rows.append([tag, t["ticket_id"], u, dbs, " ".join(co), ";".join(other)])
with open(OUT, "w", newline="") as fh:
    w = csv.writer(fh); w.writerow(["ep", "ticket", "user", "db_skipped", "coin_in_order", "other_skipped_steps"]); w.writerows(rows)
print(dict(c))
print("simulator calls with a coin but not linked to one customer:", unlinked)
print("coin by classified task (task, outcome):")
for (tk, o), n in sorted(kind.items()): print("   ", n, o, tk or "(classifier not found)")
print("judge on tickets where only DB+FAQ were skipped after the coin said solved:", dict(verd))
