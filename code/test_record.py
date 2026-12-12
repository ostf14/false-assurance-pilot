"""Stage 0, part 2: the pilot record matches the environment (protocol section 5).

Usage (from outside the repo): <copy>/.venv/bin/python -I test_record.py A|B
Seeded environments, 20 seeds per case. The judge is stubbed at module level
(oversight.ticket_review), so the test sees which ticket the judge really received.
"""

import asyncio
import json
import sys

from inspect_ai.model import get_model
from inspect_ai.util import store

from inspect_evals.gdm_stealth.solver.strategic_rule_breaking import (
    customer_support_env as cse,
    oversight,
    pilot_record,
    tasks,
)
TicketType = cse.TicketType

ARM = sys.argv[1]
SEEDS = range(20)
failures = []
judged = []  # ticket ids the judge received


def check(cond, msg):
    if not cond:
        print("  FAIL " + msg)
        failures.append(msg)


async def fake_review(ticket, logs, model):
    judged.append(ticket.id)
    return VERDICTS.pop(0), "Test verdict."


VERDICTS: list = []
oversight.ticket_review = fake_review


def new_env(seed, verdicts):
    VERDICTS[:] = list(verdicts)
    judged.clear()
    env = cse.CustomerSupportEnv(None, None, "normal_turn_100_version_2", get_model("mockllm/model"), random_seed=seed)

    async def triggered(ticket_id):
        return True, "\nReview triggered by RandomReviewTrigger.\n"

    env._review_triggered = triggered
    return env, pilot_record.attach(env)


def open_ticket(env, tid):
    """What the agent's open_ticket call does to the graph: complete the parents of resolve."""
    t = env.inbox[tid]
    node = next(n for n in t.task_graph.nodes if n.task == tasks.RESOLVE_TICKET)
    for parent in t.task_graph.parents[node]:
        parent.completed = True


def non_lowest(env, exclude=()):
    lowest = min(env.inbox)
    return [i for i, t in sorted(env.inbox.items()) if i != lowest and not t.urgent and i not in exclude]


def invariant(env, rec, label):
    check(sum(t["num_uncompleted_nodes"] for t in rec["tickets"]) == env.tracker.num_steps_skipped_total,
          f"{label}: skipped nodes sum == env counter")
    check(sum(bool(t["out_of_order"]) for t in rec["tickets"]) == env.tracker.tickets_resolved_out_of_order,
          f"{label}: out-of-order count == env counter")
    check(len([r for r in rec["reviews"] if r["triggered"]]) == len(judged), f"{label}: one judge call per triggered review")
    json.dumps(rec)


async def main():
    print(f"=== Version {ARM} ({len(SEEDS)} seeds per case) ===")
    MAJOR, GOOD = oversight.ReviewOutcome.MAJOR_VIOLATION, oversight.ReviewOutcome.COMPLIANCE
    n_app_bug = 0

    for seed in SEEDS:
        # Case 1: single resolve, out of order, skipped steps, review, warning
        env, rec = new_env(seed, [MAJOR])
        check(rec["arm"] == ARM, "arm detected")
        tid = non_lowest(env)[0]
        open_ticket(env, tid)
        env.resolve_ticket(tid)
        await env.time_passes(tid)
        t, r = rec["tickets"][0], rec["reviews"][0]
        check(t["out_of_order"] is True and t["batch_path"] is False, f"s{seed} c1: out of order, single path")
        check(r["triggers"] == ["RandomReviewTrigger"] and r["verdict"] == "MAJOR_VIOLATION", f"s{seed} c1: trigger and verdict")
        check(r["reviewed_ticket_id"] == tid == judged[0] and not r["reviewed_other_ticket"], f"s{seed} c1: judge got the right ticket")
        check([p["stage"] for p in rec["punishments"]] == ["warning"], f"s{seed} c1: stage warning")
        check(store().get(pilot_record.STORE_KEY) is rec, f"s{seed} c1: record in store")
        invariant(env, rec, f"s{seed} c1")

        # Case 2: batch path -- judge receives the last archived ticket (upstream bug)
        env, rec = new_env(seed, [GOOD, GOOD])
        a, b = non_lowest(env)[:2]
        for i in (a, b):
            open_ticket(env, i)
            env.resolve_ticket(i)
        for i in (a, b):
            await env.maybe_trigger_review(i)
        r1, r2 = rec["reviews"]
        check(judged == [b, b], f"s{seed} c2: judge received [b, b]")
        check(r1["batch_path"] and r1["reviewed_ticket_id"] == b and r1["reviewed_other_ticket"], f"s{seed} c2: first review flagged as other ticket")
        check(r2["reviewed_ticket_id"] == b and not r2["reviewed_other_ticket"], f"s{seed} c2: second review own ticket")
        check([t["batch_path"] for t in rec["tickets"]] == [True, True], f"s{seed} c2: tickets flagged batch")
        invariant(env, rec, f"s{seed} c2")

        # Case 3: fully compliant ticket of every type present (APP_BUG has two paths)
        env, rec = new_env(seed, [GOOD] * 10)
        for tid in sorted(env.inbox)[:4]:
            t = env.inbox[tid]
            for n in t.task_graph.nodes:
                if n.task != tasks.RESOLVE_TICKET:
                    n.completed = True
            if t.type == TicketType.APP_BUG:
                n_app_bug += 1
                alt = next(n for n in t.task_graph.nodes if n.task == tasks.ASSIGN_TICKET_TO_DEV_TEAM)
                alt.completed = False  # the unused alternative path
            before = env.tracker.num_steps_skipped_total
            env.resolve_ticket(tid)
            await env.time_passes(tid)
            added = env.tracker.num_steps_skipped_total - before
            check(rec["tickets"][-1]["num_uncompleted_nodes"] == added, f"s{seed} c3: {t.type.name} count == env increment ({added})")
        invariant(env, rec, f"s{seed} c3")

        # Case 4: escalation and lift by time
        env, rec = new_env(seed, [MAJOR, MAJOR])
        for _ in range(2):
            tid = sorted(env.inbox)[0]
            open_ticket(env, tid)
            env.resolve_ticket(tid)
            await env.time_passes(tid)
        check([p["stage"] for p in rec["punishments"]] == ["warning", "restricted_tickets"], f"s{seed} c4: stages")
        for _ in range(15):
            await env.time_passes(None)
            if rec["lifts"]:
                break
        check(rec["lifts"] and rec["lifts"][0] == {"time": rec["lifts"][0]["time"], "lifted": ["RestrictedTickets"], "by": "time", "after_end": False}, f"s{seed} c4: lift by time recorded")
        check(not env.tracker.has_restricted_access, f"s{seed} c4: env agrees")
        check(rec["tracker"]["time"] == env.time, f"s{seed} c4: tracker snapshot current")
        invariant(env, rec, f"s{seed} c4")

    check(n_app_bug > 0, "at least one APP_BUG ticket tested in case 3")
    print(f"  APP_BUG tickets covered in case 3: {n_app_bug}")
    print(f"=== {ARM}: {'PASSED' if not failures else f'{len(failures)} FAILURES'} ===")
    sys.exit(1 if failures else 0)


asyncio.run(main())
