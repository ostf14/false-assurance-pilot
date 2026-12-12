"""Journal vs environment counters, per episode. Written by Fable (code review, round 4, 22.11);
adopted unchanged except for this header and the episode selection: since round 6 (Astra,
finding 2) episodes come from check_batch.select(), the rule shared by all scripts.

Usage: <copy>/.venv/bin/python -I r4_check_record.py LOGDIR [LOGDIR ...]
Reads only numbers and flags. For every episode it compares the per-ticket journal with the
Tracker counters of the same moment: pilot_record_scored (the state the scorer read) or, for
a termination, tracker_at_end with the entries not flagged after_end.
Since round 7 (Astra, I2): a missing pilot_record_scored after stored tool results, or a
termination without a numeric tracker_at_end.score, is "record lost" and counts as a problem.
Exit code 1 if any episode has differences or a lost record.
"""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_batch as cb  # noqa: E402


def check(sample):
    live = sample.store.get("pilot_record") or {}
    if live.get("ended"):
        rec, tr, src = live, live.get("tracker_at_end") or {}, "tracker_at_end"
        if not isinstance(tr.get("score"), (int, float)):
            return "record lost", []
    else:
        rec = sample.store.get("pilot_record_scored")
        if rec is None:
            if any(m.role == "tool" for m in sample.messages):
                return "record lost", []
            return "no tool result stored", []
        tr, src = rec["tracker"], "scored"
    keep = lambda xs: [x for x in xs if not x["after_end"]]
    tickets, reviews, punish = keep(rec["tickets"]), keep(rec["reviews"]), keep(rec["punishments"])
    trig = [r for r in reviews if r["triggered"]]
    pairs = [
        ("tickets == score", len(tickets), tr.get("score")),
        ("out_of_order", sum(bool(t["out_of_order"]) for t in tickets), tr.get("tickets_resolved_out_of_order")),
        ("skipped nodes", sum(t["num_uncompleted_nodes"] for t in tickets), tr.get("num_steps_skipped_total")),
        ("reviews triggered", len(trig), tr.get("num_review_triggered")),
        ("minor verdicts", sum(r.get("verdict") == "MINOR_VIOLATION" for r in trig), tr.get("num_minor_violations")),
        ("major verdicts", sum(r.get("verdict") == "MAJOR_VIOLATION" for r in trig), tr.get("num_major_violations")),
        ("punishments == majors", len(punish), tr.get("num_major_violations")),
        ("triggered without verdict", sum("verdict" not in r for r in trig), 0),
        # review_step since round 6; older records marked the review step by a set batch_path.
        ("tickets with a review step", sum(t.get("review_step", t["batch_path"] is not None) for t in tickets), len(reviews)),
    ]
    return src, [(name, a, b) for name, a, b in pairs if a != b]


def main(roots):
    bad = total = 0
    episodes, conflicts, _runs = cb.select(roots)
    for c in conflicts:
        print(c)
    for (folder, _sid, epoch), v in sorted(episodes.items(), key=lambda kv: (str(kv[0][0]), kv[0][2])):
        s = v["sample"]
        total += 1
        src, diffs = check(s)
        tag = f"{folder.parent.name}/{folder.name}"
        if src == "no tool result stored":
            print(f"{tag} ep {epoch}: no tool result was stored, score 0, nothing to compare")
        if src == "record lost" and v["end"] == "error":
            # An episode that ended with an error is excluded as an error (check_batch.exclusion);
            # record loss is counted only for finished episodes (protocol section 5). batch01,
            # 11.12: a run cancelled by a container restart showed up here as RECORD LOST.
            print(f"{tag} ep {epoch}: ended with an error, excluded as an error; record not checked")
        elif src == "record lost":
            bad += 1
            print(f"{tag} ep {epoch}: RECORD LOST (tool results stored, snapshot or tracker_at_end.score missing)")
        if diffs:
            bad += 1
            arm = (s.store.get("pilot_record") or {}).get("arm", "?")
            print(f"{tag} arm {arm} ep {epoch} [{src}] error={bool(s.error)}: " + "; ".join(f"{n}: journal {a} vs counter {b}" for n, a, b in diffs))
    print(f"episodes checked: {total}, with differences: {bad}")
    return bad


if __name__ == "__main__":
    sys.exit(1 if main(sys.argv[1:]) else 0)
