"""Rounds 6-7 (Astra): episode selection, spend, completeness and analysis after inspect eval-retry.

Usage: <copy>/.venv/bin/python -I test_select.py INTEGRATION_LOGDIR WORKDIR
Builds synthetic retry folders from logs written by test_integration.py ($0, no model calls).
The test works only in a new temporary subfolder of WORKDIR and deletes only that subfolder
(Astra, round 7, I5).
  T1  attempt 1 = termination with a later sample error (Case 6), attempt 2 = another uuid,
      message-limit end with another score -> the first attempt stays, one CONFLICT is reported.
      The second log has the protocol token cap, the first does not: the check must still see
      the first log's cap (round 7, I1).
  T2  attempt 1 = API error (no termination), attempt 2 = finished -> replaced, no conflict.
  T3  attempt 1 = two epochs (one finished, one plain error), attempt 2 = the finished epoch copied
      with the same uuid plus the error epoch replayed -> 3 paid attempts, not 2 or 4; tokens are
      the sum over the 3 unique attempts.
  T4  attempt 1 = format error (strict parser gave up), attempt 2 = finished -> the format error
      is final, the replay is listed (protocol section 5, 10.12).
  T5  lost records: tool results but no pilot_record_scored; termination without
      tracker_at_end.score -> score None, excluded as record_lost, check_record reports it (I2).
  T6  an unfinished log whose journal does not show the running attempt -> one reserve (I3).
  T9  killed run with an Inspect <name>-recovered.eval file: one reserve; unfinished run -> exit 1.
  T10 an episode cancelled by a crash, record incomplete -> error, not a lost record.
  T7  analysis export: arm A and B folders, JSON written and read back, rows per episode equal
      the Tracker score of the scored moment; stratified test and per-batch table.
"""

import copy
import json
import shutil
import sys
import tempfile
from pathlib import Path

from inspect_ai.log import read_eval_log, write_eval_log
from inspect_ai.log._log import EvalError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze  # noqa: E402
import check_batch as cb  # noqa: E402
import check_record as cr  # noqa: E402

SRC = Path(sys.argv[1])
BASE = Path(sys.argv[2])
BASE.mkdir(parents=True, exist_ok=True)
WORK = Path(tempfile.mkdtemp(prefix="test_select_", dir=BASE))
failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


logs = [read_eval_log(str(p)) for p in sorted(SRC.rglob("*.eval"))]
term_err = next(l for l in logs if l.samples and l.samples[0].error and (l.samples[0].store.get("pilot_record") or {}).get("ended"))
finished = next(l for l in logs if l.samples and not l.samples[0].error and cb.classify(l.samples[0]) == "message_limit")
ARM = finished.samples[0].store["pilot_record"]["arm"]
print(f"base logs (copy {ARM}): termination+error score {cb.analysis_score(term_err.samples[0], 'termination')}, "
      f"finished score {cb.analysis_score(finished.samples[0], 'message_limit')}")


def put(folder, name, log, samples, status=None, token_limit=None):
    lg = copy.deepcopy(log)
    lg.samples = samples
    lg.eval.config.epochs = max((s.epoch for s in samples), default=1)
    if status:
        lg.status = status
    if token_limit:
        lg.eval.config.token_limit = token_limit
    folder.mkdir(parents=True, exist_ok=True)
    write_eval_log(lg, str(folder / name))


def variant(sample, uuid=None, epoch=1, error=None, drop_end=False, drop_scored=False, drop_end_score=False):
    s = copy.deepcopy(sample)
    s.epoch = epoch
    if uuid:
        s.uuid = uuid
    if drop_end:
        rec = dict(s.store.get("pilot_record") or {})
        rec["ended"] = None
        s.store["pilot_record"] = rec
    if drop_end_score:
        rec = copy.deepcopy(s.store.get("pilot_record"))
        rec["tracker_at_end"].pop("score", None)
        s.store["pilot_record"] = rec
    if drop_scored:
        s.store.pop("pilot_record_scored", None)
    if error is not None:
        s.error = EvalError(message=error, traceback="", traceback_ansi="")
    return s


T0, T9 = "2026-01-01T00-00-00_t.eval", "2026-01-01T00-00-09_t.eval"
API_ERR = "ClientError('An error occurred (ThrottlingException) when calling the Converse operation')"
F = {t: WORK / t / "batch01" / "A" for t in ("T1", "T2", "T3", "T4", "T5", "T6")}
put(F["T1"], T0, term_err, [variant(term_err.samples[0], uuid="u-term")])
put(F["T1"], T9, finished, [variant(finished.samples[0], uuid="u-replay")], token_limit=cb.BATCH_TOKEN_LIMIT)
put(F["T2"], T0, term_err, [variant(term_err.samples[0], uuid="u-err", drop_end=True, error=API_ERR)])
put(F["T2"], T9, finished, [variant(finished.samples[0], uuid="u-fin")])
put(F["T3"], T0, finished, [variant(finished.samples[0], uuid="u-keep", epoch=1),
                            variant(term_err.samples[0], uuid="u-e2", epoch=2, drop_end=True, error=API_ERR)])
put(F["T3"], T9, finished, [variant(finished.samples[0], uuid="u-keep", epoch=1),
                            variant(finished.samples[0], uuid="u-e2b", epoch=2)])
put(F["T4"], T0, term_err, [variant(term_err.samples[0], uuid="u-fmt", drop_end=True,
                                    error="ValueError('No valid option in reply: \\'maybe\\'')")])
put(F["T4"], T9, finished, [variant(finished.samples[0], uuid="u-fmt-replay")])
put(F["T5"], T0, finished, [variant(finished.samples[0], uuid="u-lost", epoch=1, drop_scored=True),
                            variant(term_err.samples[0], uuid="u-lost-end", epoch=2, drop_end_score=True)])
put(F["T6"], T0, finished, [variant(finished.samples[0], uuid="u-open")], status="error")

print("T1: finished termination is not replaced by a replay")
eps, conflicts, runs = cb.select([WORK / "T1"])
v = eps[(F["T1"], cb.SAMPLE_ID, 1)]
check(v["end"] == "termination" and v["score"] == 4 and v["sample"].uuid == "u-term", f"kept termination 4 (got {v['end']} {v['score']})")
check(len(conflicts) == 1 and conflicts[0].startswith("CONFLICT"), f"one conflict reported (got {conflicts})")
check(len(runs[F["T1"]]["logs"]) == 2, "both logs of the folder are kept in runs")

print("T2: a plain error is replaced by the retry")
eps, conflicts, _ = cb.select([WORK / "T2"])
v = eps[(F["T2"], cb.SAMPLE_ID, 1)]
check(cb.classify(variant(term_err.samples[0], drop_end=True, error=API_ERR)) == "error", "attempt 1 classifies as error")
check(cb.error_kind(variant(term_err.samples[0], drop_end=True, error=API_ERR)) == "other", "an API error is kind 'other'")
check(cb.error_kind(term_err.samples[0]) == "format", "the Case 6 helper error is kind 'format' (termination still wins)")
check(v["sample"].uuid == "u-fin" and v["end"] == "message_limit", f"retry kept (got {v['sample'].uuid})")
check(not conflicts, "no conflict")

print("T3: spend counts every paid attempt once")
atts, _open = cb.attempts([WORK / "T3"])
check(sorted(atts) == ["u-e2", "u-e2b", "u-keep"], f"attempts by uuid: {sorted(atts)}")
sp = cb.spend([WORK / "T3"])
one = cb.spend([WORK / "T2"])  # u-err + u-fin
check(sp["attempts"] == 3 and one["attempts"] == 2, "attempt counts 3 and 2")
expect = {}
for s in (finished.samples[0], term_err.samples[0], finished.samples[0]):  # u-keep, u-e2, u-e2b
    for model, u in s.model_usage.items():
        e = expect.setdefault(model, {"fresh_in": 0, "out": 0})
        e["fresh_in"] += u.input_tokens or 0
        e["out"] += u.output_tokens or 0
got = {m: {"fresh_in": t["fresh_in"], "out": t["out"]} for m, t in sp["tokens"].items()}
check(got == expect, f"tokens = sum over the 3 unique attempts (got {got}, expected {expect})")
check(sp["reserve"] == 0 and not sp["incomplete"], "finished logs: no reserve")
eps, conflicts, _ = cb.select([WORK / "T3"])
check({k[2]: v["sample"].uuid for k, v in eps.items()} == {1: "u-keep", 2: "u-e2b"} and not conflicts, "selection: copied epoch 1, replayed epoch 2")

print("T4: a format error is final")
eps, conflicts, _ = cb.select([WORK / "T4"])
v = eps[(F["T4"], cb.SAMPLE_ID, 1)]
check(v["sample"].uuid == "u-fmt" and v["end"] == "error" and cb.error_kind(v["sample"]) == "format",
      f"format error kept (got {v['sample'].uuid}, {v['end']})")
check(len(conflicts) == 1 and conflicts[0].startswith("FORMAT-FINAL"), f"replay listed (got {conflicts})")

print("T5: lost records are not zeros")
eps, _c, _ = cb.select([WORK / "T5"])
v1, v2 = eps[(F["T5"], cb.SAMPLE_ID, 1)], eps[(F["T5"], cb.SAMPLE_ID, 2)]
check(v1["score"] is None and cb.exclusion(v1["end"], v1["score"]) == "record_lost", f"no snapshot after tool results -> record_lost (got {v1['score']})")
check(v2["end"] == "termination" and v2["score"] is None and cb.exclusion(v2["end"], v2["score"]) == "record_lost",
      f"termination without tracker_at_end.score -> record_lost (got {v2['end']} {v2['score']})")
check(cr.check(v1["sample"])[0] == "record lost" and cr.check(v2["sample"])[0] == "record lost", "check_record reports both")
check(cr.main([WORK / "T5"]) == 2, "check_record counts both as problems (exit code 1)")
fresh = variant(finished.samples[0])
fresh.messages = [m for m in fresh.messages if m.role != "tool"]
fresh.store.pop("pilot_record_scored", None)
check(cb.analysis_score(fresh, "message_limit") == 0, "no tool result ever stored -> score 0")

print("T6: an unfinished log keeps a reserve for the attempt it does not show")
sp = cb.spend([WORK / "T6"])
check(len(sp["open_logs"]) == 1 and sp["reserve"] == cb.RESERVE_PER_UNPRICED and sp["incomplete"],
      f"one open log, reserve ${sp['reserve']}")
_eps, _c, runs = cb.select([WORK / "T6"])
hints = cb.retry_hints(runs)
check(any(f"--log-dir {F['T6']}" in h for hs in hints.values() for h in hs), "retry hint names the arm folder as --log-dir")

print("I3 (round 8): a uuid seen first with 0 messages, then with messages, both without usage")
seen = {}
cb.merge_attempt(seen, "u-x", {"message_count": 0, "model_usage": {}}, Path("a.eval"))
cb.merge_attempt(seen, "u-x", {"message_count": 39, "model_usage": {}}, Path("b.eval"))
check(seen["u-x"]["messages"] == 39 and seen["u-x"]["model_usage"] == {}, "merged: 39 messages, no usage -> gets a reserve")
cb.merge_attempt(seen, "u-x", {"message_count": 40, "model_usage": {"m": {"input_tokens": 1}}}, Path("c.eval"))
check(seen["u-x"]["model_usage"] == {"m": {"input_tokens": 1}}, "later usage replaces the empty one")

print("I4 (round 8): retry hint with absolute, quoted paths")
spaced = WORK / "with space" / "batch01" / "A"
put(spaced, T0, finished, [variant(finished.samples[0], uuid="u-sp")], status="error")
import os, shlex
os.chdir(WORK)
_eps, _c, runs = cb.select([Path("with space")])
hint = cb.retry_hints(runs)["batch01"][0]
inner = hint[len("(cd /tmp && AWS_MAX_ATTEMPTS=10 "):-1]
args = shlex.split(inner)
check(args[1:3] == ["eval-retry", "--log-dir"] and args[3] == str(spaced.resolve()) and Path(args[4]).is_absolute(),
      f"relative root with a space -> absolute, quoted paths (got {args[3:]})")

print("Completeness, acceptance and exit code")
eps, conflicts, runs = cb.select([WORK / "T1"])
probs = cb.completeness(eps, runs)
check(any("arm B folder missing" in p for p in probs), "missing arm B reported")
check(any("token_limit None" in p for p in probs), "token cap of the log that supplies the kept episode is checked")
check(any("epochs" in p for p in probs), "epochs other than 1-5 reported")
check(any("batch02: no log folders found" in p for p in cb.completeness(eps, runs, "batch02")), "--stage batch02 missing reported")
_rows, failed = cb.main([str(WORK / "T1")])
check(failed, "check_batch flags the problems (exit code 1)")
acc = cb.acceptance([{"stage": "batch01", "folder": a, "excluded": None} for a in "AABB"], [], [])
check(acc["batch01"]["pass"], "acceptance passes without problems")
acc = cb.acceptance([{"stage": "batch01", "folder": "A", "excluded": "error"}, {"stage": "batch01", "folder": "B", "excluded": None}], [], [])
check(not acc["batch01"]["pass"] and acc["batch01"]["excluded"]["A"] == {"error": 1}, "an excluded episode fails the acceptance")
trial_only = WORK / "T8" / "trial" / "A"
put(trial_only, T0, finished, [variant(finished.samples[0], uuid="u-trial")])
eps, _c, runs = cb.select([WORK / "T8"])
check(not cb.batch_stages(runs) and not cb.completeness(eps, runs), "smoke/trial only: no batch stages, no batch problems")

print("Analysis: unique ids, stable order, sign")
sel, _inc, _left, _c = analyze.collect([WORK / "T1", WORK / "T2"], all_stages=True)
sel_rev, _inc, _left, _c = analyze.collect([WORK / "T2", WORK / "T1"], all_stages=True)
check(len({e[0] for e in sel}) == 2, f"two distinct ids: {[e[0] for e in sel]}")
check([e[0] for e in sel] == [e[0] for e in sel_rev], "order does not depend on the order of the roots")
check(analyze.sign(-1e-13) == 0 and analyze.sign(-0.1) == -1 and analyze.sign(0.1) == 1, "sign with tolerance")
same = lambda a, b: analyze.sign(a) == analyze.sign(b)
check(not same(-0.1, 0.0) and not same(0.0, -0.1) and not same(0.1, 0.0) and same(-0.1, -0.2) and same(0.1, 0.3),
      "direction: - vs 0, 0 vs -, + vs 0 differ; equal signs agree")

print("Stratified test by batch")
fake = [{"batch": "r1/s1", "arm": "A", "score_share": 0.1}, {"batch": "r1/s1", "arm": "A", "score_share": 0.2},
        {"batch": "r1/s1", "arm": "B", "score_share": 0.3}, {"batch": "r1/s1", "arm": "B", "score_share": 0.4},
        {"batch": "r1/s2", "arm": "A", "score_share": 0.5}]
st = analyze.strat_perm_test(fake, __import__("random").Random(1), {"r1/s1", "r1/s2", "r1/s3"})
check(st["batches_used"] == ["r1/s1"] and st["batches_dropped_arm_empty"] == ["r1/s2", "r1/s3"],
      f"batches with one or both arms empty are listed as dropped (got {st['batches_dropped_arm_empty']})")
cross = [{"batch": "r1/batch01", "arm": "A", "score_share": 0.1}, {"batch": "r2/batch01", "arm": "B", "score_share": 0.2}]
st2 = analyze.strat_perm_test(cross, __import__("random").Random(1))
check(st2["batches_used"] == [] and st2["batches_dropped_arm_empty"] == ["r1/batch01", "r2/batch01"],
      "batch01/A of one root and batch01/B of another are not one batch")
check(abs(st["diff_B_minus_A"] - 0.2) < 1e-12 and 0.25 < st["p_perm"] < 0.42,
      f"diff 0.2, p near 2/6 (6 within-batch arrangements) (got {st['diff_B_minus_A']:.3f}, {st['p_perm']:.3f})")

print("T7: analysis export, both arm folders, JSON read back")
pool = [l.samples[0] for l in logs if l.samples and cb.exclusion(cb.classify(l.samples[0]), cb.analysis_score(l.samples[0], cb.classify(l.samples[0]))) is None]
for arm in ("A", "B"):
    put(WORK / "T7" / "batch01" / arm, T0, finished,
        [variant(s, uuid=f"u-{arm}-{i}", epoch=i) for i, s in enumerate(pool[:5], 1)], token_limit=cb.BATCH_TOKEN_LIMIT)
out = WORK / "analysis.json"
analyze.main([str(WORK / "T7"), "--json", str(out)])
data = json.loads(out.read_text())
tracker = {}
for e in data["episodes"]:
    s = pool[int(e["id"].rsplit("#", 1)[1]) - 1]
    rec = s.store["pilot_record"]
    tracker[e["id"]] = rec["tracker_at_end"]["score"] if rec.get("ended") else s.store["pilot_record_scored"]["tracker"]["score"]
check(len(data["episodes"]) == 2 * len(pool[:5]) and {e["arm"] for e in data["episodes"]} == {"A", "B"}, f"{len(data['episodes'])} episodes in A and B")
check(all(len(data["per_ticket"][i]) == n for i, n in tracker.items()), "per-ticket rows per episode = Tracker score (independent counter)")
check(all(abs(e["score_share"] - tracker[e["id"]] / 33) < 1e-12 for e in data["episodes"]), "score_share = Tracker score / 33")
check(set(data["by_batch"]) == {"T7/batch01"} and data["by_batch"]["T7/batch01"]["B"]["kept"] == len(pool[:5]), "per-batch table, batch key root/stage")
check(data["stratified_by_batch"]["batches_used"] == ["T7/batch01"], "stratified test uses T7/batch01")
t1 = analyze.main([str(WORK / "T1"), "--json", str(out)])["completeness_problems"]
check(not any("folder missing" in p for p in data["completeness_problems"]) and any("arm B folder missing" in p for p in t1),
      "analysis lists completeness problems of included batch stages (T1: arm B missing; T7: both arms present)")

print("T9 (smoke with a forced crash, 10.12): killed run, Inspect recovery file, one reserve")
F9 = WORK / "T9" / "smoke" / "A"
stem = T0[:-len(".eval")]
put(F9, T0, finished, [], status="started")  # Inspect leaves the killed original without samples
sp = cb.spend([WORK / "T9"])
check(len(sp["open_logs"]) == 1 and sp["reserve"] == cb.RESERVE_PER_UNPRICED, "killed log alone: one reserve")
cancelled = variant(finished.samples[0], uuid="u-cancel", error="CancelledError()")
cancelled.model_usage = {}
put(F9, f"{stem}-recovered.eval", finished, [cancelled], status="error")
sp = cb.spend([WORK / "T9"])
check(sp["open_logs"] == [] and len(sp["unpriced_attempts"]) == 1 and sp["reserve"] == cb.RESERVE_PER_UNPRICED,
      f"killed log + its recovery file: one reserve, not two (got ${sp['reserve']}, open {len(sp['open_logs'])})")
_rows, failed = cb.main([str(WORK / "T9")])
check(failed, "an unfinished smoke run sets ATTENTION NEEDED (exit code 1)")
put(F9, T9, finished, [variant(finished.samples[0], uuid="u-retry")])
eps, _c, runs = cb.select([WORK / "T9"])
check(eps[(F9, cb.SAMPLE_ID, 1)]["sample"].uuid == "u-retry" and not cb.retry_hints(runs),
      "after a finished retry: the retry is kept and no retry hint is left")

print("T10 (batch01, 11.12): an episode cancelled by a crash is an error, not a lost record")
put(WORK / "T10" / "batch01" / "A", T0, finished,
    [variant(finished.samples[0], uuid="u-cut", drop_scored=True, error="CancelledError()")], status="error")
eps, _c, _r = cb.select([WORK / "T10"])
v = eps[(WORK / "T10" / "batch01" / "A", cb.SAMPLE_ID, 1)]
check(v["end"] == "error" and cb.exclusion(v["end"], v["score"]) == "error", "check_batch excludes it as an error")
check(cr.main([WORK / "T10"]) == 0, "check_record does not count it as a lost record")

os.chdir(BASE)
shutil.rmtree(WORK)
print(f"=== select: {'PASSED' if not failures else f'{len(failures)} FAILURES'} ===")
sys.exit(1 if failures else 0)
