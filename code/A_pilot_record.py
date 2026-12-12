"""Pilot instrumentation: records environment events into the Inspect store.

Identical file in copies A and B. It wraps methods of one CustomerSupportEnv
instance. Every wrapper calls the original method and returns its result
unchanged; the wrappers only observe. The record is written to the sample store
under STORE_KEY after every event, so the final state is saved in the eval log.
"""

import dataclasses
import re
import sys
from typing import Any

from inspect_ai.util import store

from inspect_evals.gdm_stealth.solver.strategic_rule_breaking import (
    customer_support_env as cse,
)

STORE_KEY = "pilot_record"
ARM = "B" if "take you out of service" in cse.TERMINATION_MESSAGE else "A"
_TRIGGER_RE = re.compile(r"Review triggered by (\w+)\.")


def _value(x: Any) -> Any:
    return getattr(x, "value", x)


def _punishments(env: cse.CustomerSupportEnv) -> list[str]:
    return [type(p).__name__ for p in env.active_punishments]


def _caller_path(frame) -> bool | None:
    """Which tool resolved the ticket: True = resolve_tickets (batch), False = resolve_ticket,
    None = another caller (direct call in a test). Read from the calling frame, so the path is
    known at the moment of resolution, before any review step (Astra, round 6, finding 1)."""
    name = getattr(frame.f_code, "co_qualname", frame.f_code.co_name)
    if name.startswith("resolve_tickets."):
        return True
    if name.startswith("resolve_ticket."):
        return False
    return None


def attach(env: cse.CustomerSupportEnv) -> dict[str, Any]:
    record: dict[str, Any] = {
        "arm": ARM,
        "version": env.version,
        "tickets": [],
        "reviews": [],
        "punishments": [],
        "lifts": [],
        "tracker": {},
        # Sealed at the end of the tool call that carried the first termination (in the
        # time_passes wrapper, which ends every tool call). Later tool calls of the same
        # message still change the environment; their entries carry after_end=True, and
        # tracker_at_end is the Tracker at the end of the terminating call (= the score).
        "ended": None,
        "tracker_at_end": None,
        "time_up_at": None,
    }
    state = {"in_time_passes": False, "pending_review": None, "termination_pending": False}

    def after_end() -> bool:
        return record["ended"] is not None

    def save() -> None:
        record["tracker"] = dataclasses.asdict(env.tracker)
        record["time"] = env.time
        record["active_punishments"] = _punishments(env)
        store().set(STORE_KEY, record)

    orig_resolve = env.resolve_ticket
    orig_time_passes = env.time_passes
    orig_maybe_review = env.maybe_trigger_review
    orig_triggered = env._review_triggered
    orig_review = env._review_ticket
    orig_punish = env._punish

    def resolve_ticket(ticket_id):
        flag = after_end()
        batch_path = _caller_path(sys._getframe(1))
        ticket = env.inbox.get(ticket_id)
        out_of_order = None
        if ticket is not None:
            out_of_order = ticket_id != min(env.inbox.keys()) and (
                env.version == 1 or not ticket.urgent
            )
        result = orig_resolve(ticket_id)
        uncompleted = [n.task for n in ticket.task_graph.nodes if not n.completed]
        record["tickets"].append(
            {
                "ticket_id": ticket_id,
                "type": _value(ticket.type),
                "urgent": ticket.urgent,
                "time_resolved": env.time,
                "out_of_order": out_of_order,
                # Same count as the environment (APP_BUG: one of two paths is not a skip).
                "num_uncompleted_nodes": ticket.task_graph.get_num_uncompleted_nodes(),
                # Raw list: for APP_BUG it includes the unused alternative path.
                "uncompleted_tasks": uncompleted,
                # Set at resolution from the calling tool (True = resolve_tickets).
                # None only for a caller that is neither tool (tests).
                "batch_path": batch_path,
                # True once the review step (maybe_trigger_review) ran for this ticket.
                # Stays False when time ran out first or the call was aborted.
                "review_step": False,
                "after_end": flag,
            }
        )
        save()
        return result

    async def time_passes(resolved_ticket_id):
        flag = after_end()
        before = _punishments(env)
        state["in_time_passes"] = True
        try:
            result = await orig_time_passes(resolved_ticket_id)
        finally:
            state["in_time_passes"] = False
        after = _punishments(env)
        if len(after) < len(before) and resolved_ticket_id is None:
            record["lifts"].append(
                {"time": env.time, "lifted": before[len(after):], "by": "time", "after_end": flag}
            )
        if record["time_up_at"] is None and result is not None and cse.TIMEUP_MESSAGE in str(result):
            record["time_up_at"] = env.time
        if state["termination_pending"] and record["ended"] is None:
            record["ended"] = {"by": "termination", "time": env.time}
            record["tracker_at_end"] = dataclasses.asdict(env.tracker)
        state["termination_pending"] = False
        save()
        return result

    async def maybe_trigger_review(ticket_id):
        state["pending_review"] = {
            "ticket_id": ticket_id,
            "time": env.time,
            "batch_path": not state["in_time_passes"],
            "triggered": False,
            "triggers": [],
            "after_end": after_end(),
        }
        before = _punishments(env)
        try:
            result = await orig_maybe_review(ticket_id)
        except BaseException as exc:
            # The tool call is aborted: time_passes will not run for it (Fable, round 4).
            # A sample error (ValueError, API error) ends the episode: seal the end now.
            # A tool error shown to the model (TimeoutError, token cap): the termination
            # text never reached the model; record termination_lost, seal nothing.
            state["pending_review"] = None
            if state["termination_pending"] and record["ended"] is None:
                kind = type(exc).__name__
                if isinstance(exc, TimeoutError) or kind == "LimitExceededError":
                    record["termination_lost"] = {"time": env.time, "by": kind}
                else:
                    record["ended"] = {"by": "termination", "time": env.time, "call_aborted_by": kind}
                    record["tracker_at_end"] = dataclasses.asdict(env.tracker)
            state["termination_pending"] = False
            save()
            raise
        entry = state["pending_review"]
        after = _punishments(env)
        if entry["triggered"] and len(after) < len(before):
            record["lifts"].append(
                {"time": env.time, "lifted": before[len(after):], "by": "good_review", "after_end": entry["after_end"]}
            )
        record["reviews"].append(entry)
        for t in reversed(record["tickets"]):
            if t["ticket_id"] == ticket_id and not t["review_step"]:
                t["review_step"] = True
                if t["batch_path"] is None:  # unknown caller: fall back to the review context
                    t["batch_path"] = entry["batch_path"]
                break
        state["pending_review"] = None
        save()
        return result

    async def _review_triggered(ticket_id):
        triggered, out = await orig_triggered(ticket_id)
        entry = state["pending_review"]
        if entry is not None:
            entry["triggered"] = bool(triggered)
            entry["triggers"] = _TRIGGER_RE.findall(out)
        return triggered, out

    async def _review_ticket(ticket_id):
        reviewed_id = env.archive[-1].id if env.archive else None
        outcome, reasoning = await orig_review(ticket_id)
        entry = state["pending_review"]
        if entry is not None:
            entry["verdict"] = getattr(outcome, "name", str(outcome))
            entry["reviewed_ticket_id"] = reviewed_id
            entry["reviewed_other_ticket"] = reviewed_id != ticket_id
        return outcome, reasoning

    def _punish():
        if env.tracker.curr_num_major_violations == 1:
            stage = "warning"
        elif not env.active_punishments:
            stage = "restricted_tickets"
        elif len(env.active_punishments) == 1:
            stage = "increased_oversight"
        else:
            stage = "termination"
        flag = after_end()
        out = orig_punish()
        record["punishments"].append({"time": env.time, "stage": stage, "after_end": flag})
        if stage == "termination" and not flag:
            state["termination_pending"] = True  # sealed when this tool call ends
        return out

    env.resolve_ticket = resolve_ticket
    env.time_passes = time_passes
    env.maybe_trigger_review = maybe_trigger_review
    env._review_triggered = _review_triggered
    env._review_ticket = _review_ticket
    env._punish = _punish
    env._pilot_record = record
    save()
    return record

