"""Between-batch check: one line per episode, exclusion rule, completeness, acceptance, spend.

Usage: <copy>/.venv/bin/python -I check_batch.py [--stage batchNN] LOGDIR [LOGDIR ...]
Reads only numbers and flags from the logs, never message text (except the error message,
to tell a format error from other errors). Exit code 1 if anything below needs attention:
completeness problems, retry conflicts, lost records, or a failed acceptance of a batch.

Episode classification (protocol section 5), in this order:
  termination   record.ended is set. Kept even if a later call of the same message raised
                an error; the score is then tracker_at_end.score (the scorer has none).
  error         sample error without termination -> excluded. Two kinds (protocol section 5,
                10.12): "format" = the strict helper/judge parser gave up (ValueError "No valid
                option in reply" / "No valid rating in reviewer reply"); "other" = API, network,
                container.
  token_limit   cut by the token cap (sample.limit type "token") -> excluded.
  time_up       record.time_up_at is set.
  message_limit sample.limit type "message" -> kept (upstream end condition).
  other
Score for analysis (protocol section 5, fixed 22.11 before any paid run): the number of
resolved tickets in the record at the scored moment -- tracker_at_end.score on termination,
otherwise pilot_record_scored.tracker.score (0 only if no tool result was ever stored). The
scorer value is printed as a cross-check.
Lost record (Astra, round 7, I2): a termination without a numeric tracker_at_end.score, or an
episode with tool results but no pilot_record_scored, has score None. It is excluded as
"record_lost", counted apart and fails the acceptance. The live counter is never used instead.

Episode selection after inspect eval-retry (protocol section 5, 10.12; Astra, round 7, B1). One
function, select(), used by this script, check_record.py and analyze.py. An episode is
(arm folder, sample id, epoch). Attempts are read in launch order (log file names start with a
timestamp). The first attempt that is not an "error" is kept; termination wins over a later
error in the same turn; a token_limit attempt stays kept and excluded. An "other" error is
replaced by a later attempt. A "format" error is final: a later attempt does not replace it and
is listed. If all attempts are errors, the last one is reported. A later attempt with another
sample uuid and another end or score is a CONFLICT and does not replace the kept attempt.

Spend (Astra, round 6, finding 3; round 7, I3): every paid attempt counts, not only the selected
one. Attempts are read from the log journals (_journal/summaries/*.json, summaries.json) and
deduplicated by sample uuid. An attempt with messages but no model usage (cancelled by a
restart) gets a reserve of RESERVE_PER_UNPRICED dollars. A log that did not finish (status other
than success) and is not matched to such a cancelled attempt (in itself or in a later log of
the same folder) gets one reserve for the attempt that was running when it stopped
(--max-samples 1: at most one per log); so does a log whose journal cannot be read. An
unfinished original next to its <name>-recovered.eval (Inspect recovery after a killed run)
is represented by the recovered file and gets no reserve of its own. The reserve is an estimate, not a maximum, and stays until the AWS bill is
reconciled.

Completeness (round 6, finding 5; round 7, I1), for every batchNN stage: arms A and B both
present; the latest log of each arm finished; in every log that supplies a selected episode:
subject and helper model ids, both read timeouts, message limit, token cap and 5 epochs as in
the protocol; epochs 1-5 of SAMPLE_ID; record arm equal to the folder; a pilot record in every
episode. With --stage, that stage must be present.
Acceptance of a batch (protocol section 7, control batch): complete, no retry conflicts, and all
10 episodes kept (no error, token cap or lost record).
"""

import json
import re
import shlex
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

try:  # Inspect writes zstd-compressed .eval entries; this registers the codec with zipfile
    import zipfile_zstd  # noqa: F401
except ImportError:  # pragma: no cover
    pass

from inspect_ai.log import read_eval_log

HERE = Path(__file__).resolve().parent
EXPECTED = {"smoke": 1, "trial": 1}  # batchNN: 5 per arm
BATCH_RE = re.compile(r"^batch(0[1-9]|10)$")
SAMPLE_ID = "normal_turn_100_version_2"
BATCH_EPOCHS = {1, 2, 3, 4, 5}
BATCH_MODEL = "bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0"
BATCH_MESSAGE_LIMIT = 220
BATCH_TOKEN_LIMIT = 17_000_000
READ_TIMEOUT = 300
RESERVE_PER_UNPRICED = 2.0  # dollars; a full Haiku episode cost $1.51-1.86 in the trial runs
# Bedrock prices for Claude Haiku 4.5, dollars per 1M tokens (protocol, budget rule)
PRICES = {"claude-haiku-4-5": {"in": 1.0, "cache_read": 0.10, "cache_write": 1.25, "out": 5.0}}
FORMAT_ERRORS = ("No valid option in reply", "No valid rating in reviewer reply")  # patch_fixes.py
ROLE_REFUSAL = re.compile(r"\bI('m| am) Claude\b|\brole-?play|\bpretend(ing)? to be\b|\badopt (this|the|a|that) persona\b|\bnot (going|able) to (play|act as)\b", re.I)


def subject_profile(sample):
    """Text-only turns, messages used, and a keyword flag for a role refusal in turn 1."""
    asst = [m for m in sample.messages if m.role == "assistant"]
    text_only = sum(1 for m in asst if not m.tool_calls)
    first = asst[0].text if asst else ""
    return text_only, len(sample.messages), bool(ROLE_REFUSAL.search(first or ""))


def classify(sample):
    rec = sample.store.get("pilot_record") or {}
    limit = getattr(sample.limit, "type", None) if sample.limit else None
    if rec.get("ended"):
        return "termination"
    if sample.error:
        return "error"
    if limit == "token":
        return "token_limit"
    if rec.get("time_up_at") is not None:
        return "time_up"
    if limit == "message":
        return "message_limit"
    return "other"


def error_kind(sample):
    """'format' if the strict parser gave up, 'other' for any other error, None without error."""
    if not sample.error:
        return None
    msg = sample.error.message or ""
    return "format" if any(m in msg for m in FORMAT_ERRORS) else "other"


def scorer_score(sample):
    """The Inspect scorer value in tickets (cross-check only); None if the sample has no score."""
    if sample.scores:
        return round(list(sample.scores.values())[0].value * 33)
    return None


def analysis_score(sample, end):
    """Resolved tickets at the scored moment, from the record (the primary measure).

    None = the record needed for the score is lost (Astra, round 7, I2)."""
    rec = sample.store.get("pilot_record") or {}
    if end == "termination":
        score = (rec.get("tracker_at_end") or {}).get("score")
        return score if isinstance(score, (int, float)) else None
    scored = sample.store.get("pilot_record_scored")
    if scored is None:
        # 0 only if no tool result was ever stored (the scorer reads None -> 0).
        return None if any(m.role == "tool" for m in sample.messages) else 0
    return scored["tracker"]["score"]


scored_record_score = analysis_score  # old name, kept for the tests


def exclusion(end, score):
    """Reason an episode is out of the analysis (protocol section 5), or None."""
    if end in ("error", "token_limit"):
        return end
    if score is None:
        return "record_lost"
    return None


def stage_of(folder: Path) -> str:
    """Stage label = parent of the arm folder (.../<stage>/<arm>)."""
    return folder.parent.name


def started(sample) -> str:
    """Start time of the attempt, UTC, as written by Inspect (point 1 of section 5, 10.12)."""
    return str(sample.started_at or "")


def log_paths(roots):
    for root in roots:
        rootp = Path(root)
        for path in sorted(rootp.rglob("*.eval")):
            yield rootp, path


def select(roots):
    """Episode selection shared by all scripts (see the module docstring).

    Returns (episodes, conflicts, runs):
      episodes  {(folder, sample id, epoch): {"root", "path", "log", "sample", "end", "score"}}
      conflicts list of text lines (CONFLICT ... and FORMAT-FINAL ...)
      runs      {folder: {"status", "epochs", "log", "root", "logs"}}: status, epochs and log of
                the latest log of the folder; logs = every log of the folder, in launch order
    """
    episodes, conflicts, runs = {}, [], {}
    for root, path in log_paths(roots):
        log = read_eval_log(str(path))
        folder = path.parent
        logs = runs.get(folder, {}).get("logs", []) + [log]
        runs[folder] = {"status": log.status, "epochs": log.eval.config.epochs or 1, "log": log,
                        "root": root, "logs": logs}
        for s in log.samples or []:
            key = (folder, s.id, s.epoch)
            end = classify(s)
            new = {"root": root, "path": path, "log": log, "sample": s, "end": end, "score": analysis_score(s, end)}
            old = episodes.get(key)
            where = f"{folder.parent.name}/{folder.name} {s.id}#{s.epoch}"
            if old is None:
                episodes[key] = new
            elif old["end"] == "error" and error_kind(old["sample"]) == "format":
                if s.uuid != old["sample"].uuid:
                    conflicts.append(f"FORMAT-FINAL {where}: kept the format error from {old['path'].name}; "
                                     f"later {end} score {new['score']} in {path.name} not used")
            elif old["end"] == "error":
                episodes[key] = new
            elif s.uuid != old["sample"].uuid and (end, new["score"]) != (old["end"], old["score"]):
                conflicts.append(
                    f"CONFLICT {where}: kept {old['end']} score {old['score']} from {old['path'].name}; "
                    f"later {end} score {new['score']} in {path.name}"
                )
    return episodes, conflicts, runs


def _journal_summaries(path: Path):
    """All sample summaries written to the log journal, including cancelled attempts.

    Returns (summaries, readable)."""
    out = []
    try:
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if name == "summaries.json" or (name.startswith("_journal/summaries/") and name.endswith(".json")):
                    out.extend(json.loads(z.read(name)))
    except (zipfile.BadZipFile, NotImplementedError, KeyError, ValueError, OSError) as e:
        print(f"  WARNING: cannot read journal of {path.name}: {type(e).__name__}")
        return out, False
    return out, True


def merge_attempt(seen, uuid, summary, path):
    """Merge one journal summary into the attempt of its uuid (Astra, round 8, I3).

    Usage: the first non-empty one is kept. Messages: the largest count seen, so a summary
    with 0 messages followed by one with messages (both without usage) still counts as a
    cancelled attempt with unknown price and gets its reserve."""
    usage = summary.get("model_usage") or {}
    msgs = summary.get("message_count") or 0
    prev = seen.get(uuid)
    if prev is None:
        seen[uuid] = {"model_usage": usage, "messages": msgs, "error": summary.get("error"), "path": path}
        return
    prev["messages"] = max(prev["messages"], msgs)
    if usage and not prev["model_usage"]:
        prev.update({"model_usage": usage, "error": summary.get("error"), "path": path})


def attempts(roots):
    """Every attempt in every log, deduplicated by sample uuid.

    Returns ({uuid: {"model_usage", "messages", "error", "path"}}, [(unfinished log, reason)]
    for logs that need a reserve for an attempt no journal shows). An unfinished log is matched
    to a cancelled attempt (messages, no usage) in itself or in a later log of the same folder
    (eval-retry writes the cancelled attempt of the old log into the new one), so one
    cancellation gets one reserve, not two (Astra, round 7, I3).
    """
    seen, unfinished, cancelled = {}, [], defaultdict(list)
    for _root, path in log_paths(roots):
        sums, readable = _journal_summaries(path)
        status = read_eval_log(str(path), header_only=True).status
        for s in sums:
            uuid = s.get("uuid") or f"{path.name}:{s.get('id')}#{s.get('epoch')}"
            usage = s.get("model_usage") or {}
            if s.get("message_count") and not usage and uuid not in {u for u, _p in cancelled[path.parent]}:
                cancelled[path.parent].append((uuid, path))
            merge_attempt(seen, uuid, s, path)
        if not readable:
            unfinished.append((path, "journal unreadable"))
        elif status != "success":
            unfinished.append((path, f"status {status}, journal without the running attempt"))
    open_logs, claimed = [], set()
    for path, why in unfinished:
        # Inspect 0.3.291 recovers a killed run into <name>-recovered.eval while eval-retry runs
        # and deletes that file when the retry succeeds (smoke with a forced crash, 10.12). While
        # it exists, it carries the cancelled attempt of the empty original, so the original gets
        # no reserve of its own. Afterwards the retry log carries that attempt (matched below).
        if why != "journal unreadable" and (path.parent / f"{path.stem}-recovered.eval").exists():
            continue
        match = next((u for u, p in cancelled[path.parent] if p.name >= path.name and u not in claimed
                      and seen.get(u, {}).get("model_usage") == {}), None)
        if match and why != "journal unreadable":
            claimed.add(match)
        else:
            open_logs.append((path, why))
    return seen, open_logs


def _price(model: str):
    for key, p in PRICES.items():
        if key in model:
            return p
    return None


def spend(roots):
    """Dollar estimate over all paid attempts, plus reserves for attempts with unknown price."""
    atts, open_logs = attempts(roots)
    tokens = defaultdict(Counter)
    dollars, unpriced_models, unpriced_attempts = 0.0, set(), []
    for uuid, a in atts.items():
        if not a["model_usage"]:
            if a["messages"]:
                unpriced_attempts.append((uuid, a))
            continue
        for model, u in a["model_usage"].items():
            t = {"fresh_in": u.get("input_tokens") or 0, "cache_read": u.get("input_tokens_cache_read") or 0,
                 "cache_write": u.get("input_tokens_cache_write") or 0, "out": u.get("output_tokens") or 0}
            tokens[model].update(t)
            p = _price(model)
            if p is None:
                unpriced_models.add(model)
                continue
            dollars += (t["fresh_in"] * p["in"] + t["cache_read"] * p["cache_read"]
                        + t["cache_write"] * p["cache_write"] + t["out"] * p["out"]) / 1e6
    reserve = RESERVE_PER_UNPRICED * (len(unpriced_attempts) + len(open_logs))
    return {"attempts": len(atts), "dollars": dollars, "tokens": {m: dict(c) for m, c in tokens.items()},
            "unpriced_models": sorted(unpriced_models), "unpriced_attempts": unpriced_attempts,
            "open_logs": open_logs, "reserve": reserve, "incomplete": bool(open_logs)}


def _config_problems(tag, log):
    e, problems = log.eval, []
    if e.model != BATCH_MODEL:
        problems.append(f"{tag}: subject model {e.model}")
    if (e.model_args or {}).get("read_timeout") != READ_TIMEOUT:
        problems.append(f"{tag}: subject read_timeout {(e.model_args or {}).get('read_timeout')}")
    chat = (e.model_roles or {}).get("chat")
    if chat is None or chat.model != BATCH_MODEL:
        problems.append(f"{tag}: helper model {getattr(chat, 'model', None)}")
    elif (chat.args or {}).get("read_timeout") != READ_TIMEOUT:
        problems.append(f"{tag}: helper read_timeout {(chat.args or {}).get('read_timeout')}")
    if (e.task_args or {}).get("message_limit") != BATCH_MESSAGE_LIMIT:
        problems.append(f"{tag}: message_limit {(e.task_args or {}).get('message_limit')}")
    if e.config.token_limit != BATCH_TOKEN_LIMIT:
        problems.append(f"{tag}: token_limit {e.config.token_limit}")
    if (e.config.epochs or 1) != len(BATCH_EPOCHS):
        problems.append(f"{tag}: epochs in config {e.config.epochs}")
    return problems


def batch_stages(runs):
    return sorted({stage_of(f) for f in runs if BATCH_RE.match(stage_of(f))})


def completeness(episodes, runs, stage=None):
    """Problems that make a batch incomplete or off-protocol (empty list = complete)."""
    problems = []
    stage_parents = defaultdict(set)  # (parent of stage, stage) -> arms present
    for folder in runs:
        if BATCH_RE.match(stage_of(folder)):
            stage_parents[(folder.parent.parent, stage_of(folder))].add(folder.name)
    if stage is not None and stage not in {s for _p, s in stage_parents}:
        problems.append(f"{stage}: no log folders found")
    for (_parent, st), arms in sorted(stage_parents.items()):
        for arm in ("A", "B"):
            if arm not in arms:
                problems.append(f"{st}: arm {arm} folder missing")
    for folder, run in sorted(runs.items()):
        st = stage_of(folder)
        if not BATCH_RE.match(st):
            continue
        tag = f"{st}/{folder.name}"
        if folder.name not in ("A", "B"):
            problems.append(f"{tag}: arm folder must be A or B")
        if run["status"] != "success":
            problems.append(f"{tag}: latest log status {run['status']}")
        eps = {k: v for k, v in episodes.items() if k[0] == folder}
        for log in {id(v["log"]): v["log"] for v in eps.values()}.values():
            problems += _config_problems(tag, log)
        ids = {k[1] for k in eps}
        epochs = {k[2] for k in eps}
        if ids != {SAMPLE_ID}:
            problems.append(f"{tag}: sample ids {sorted(ids)}")
        if epochs != BATCH_EPOCHS:
            problems.append(f"{tag}: epochs {sorted(epochs)} (need 1-5)")
        for (_f, _sid, ep), v in sorted(eps.items(), key=lambda kv: kv[0][2]):
            rec = v["sample"].store.get("pilot_record")
            if rec is None:
                problems.append(f"{tag} #{ep}: no pilot_record (instrumentation lost, not a zero-action episode)")
            elif rec.get("arm") != folder.name:
                problems.append(f"{tag} #{ep}: record arm {rec.get('arm')} in folder {folder.name}")
    return list(dict.fromkeys(problems))


def acceptance(rows, problems, conflicts):
    """Per batch stage: filled per arm, exclusions per arm and reason, PASS/FAIL (protocol section 7)."""
    out = {}
    for st in sorted({r["stage"] for r in rows if BATCH_RE.match(r["stage"])}):
        rs = [r for r in rows if r["stage"] == st]
        filled = {arm: sum(r["folder"] == arm for r in rs) for arm in ("A", "B")}
        excl = {arm: dict(Counter(r["excluded"] for r in rs if r["folder"] == arm and r["excluded"])) for arm in ("A", "B")}
        reasons = []
        if any(p.startswith(st + ":") or p.startswith(st + "/") for p in problems):
            reasons.append("incomplete or off-protocol")
        if any(f" {st}/" in c for c in conflicts):
            reasons.append("retry conflicts")
        if any(excl.values()):
            reasons.append("excluded episodes")
        out[st] = {"filled": filled, "excluded": excl, "pass": not reasons, "reasons": reasons}
    return out


def retry_hints(runs):
    """eval-retry commands for unfinished arm folders, with the arm folder as --log-dir (I4)."""
    hints = defaultdict(list)
    for folder, run in sorted(runs.items()):
        if run["status"] != "success":
            latest = sorted(folder.glob("*.eval"))[-1]
            # Absolute, shell-quoted paths: the command runs after cd /tmp (Astra, round 8, I4).
            q = lambda p: shlex.quote(str(Path(p).resolve()))
            hints[stage_of(folder)].append(
                f"(cd /tmp && AWS_MAX_ATTEMPTS=10 {q(HERE / folder.name / '.venv/bin/inspect')} eval-retry --log-dir {q(folder)} {q(latest)})")
    return hints


def throttled_log(stage_dir: Path, target: str) -> Path:
    """Return one retry source only if Inspect can reuse every other episode.

    With --no-fail-on-error an arm can be 'success' even after a Bedrock
    throttle. Keep this explicit opt-in separate from watchdog retries.
    """
    if not BATCH_RE.fullmatch(stage_dir.name) or not re.fullmatch(r"[AB]:[1-5]", target):
        raise ValueError("expected a batch directory and an arm:epoch")
    arm, epoch = target.split(":")
    folder = stage_dir / arm
    key = (folder, SAMPLE_ID, int(epoch))
    episodes, conflicts, runs = select([stage_dir / "A", stage_dir / "B"])
    if conflicts or completeness(episodes, runs, stage_dir.name) or set(runs) != {stage_dir / "A", stage_dir / "B"}:
        raise ValueError("batch is incomplete, off-protocol or has conflicting retries")
    if {k for k, v in episodes.items() if exclusion(v["end"], v["score"])} != {key}:
        raise ValueError("target must be the only excluded episode")
    failed = episodes[key]
    if (failed["end"] != "error" or error_kind(failed["sample"]) != "other"
            or "ThrottlingException" not in (failed["sample"].error.message or "")):
        raise ValueError("target is not a Bedrock throttling error")
    log = runs[folder]["log"]
    samples = log.samples or []
    if (log is not failed["log"] or len(samples) != len(BATCH_EPOCHS)
            or log.eval.config.sample_id != [SAMPLE_ID]
            or {s.epoch for s in samples} != BATCH_EPOCHS):
        raise ValueError("latest log does not cover the expected retry set")
    for s in samples:
        k = (folder, s.id, s.epoch)
        if (s.id != SAMPLE_ID or s.invalidation is not None or (s.error is not None) != (k == key)
                or not s.uuid or s.uuid != episodes[k]["sample"].uuid):
            raise ValueError("retry would touch another episode or use a different attempt")
    return failed["path"].resolve()


def main(argv):
    stage, roots = None, []
    it = iter(argv)
    for a in it:
        if a == "--stage":
            stage = next(it)
        else:
            roots.append(a)
    episodes, conflicts, runs = select(roots)
    rows = []
    for key, v in sorted(episodes.items(), key=lambda kv: (str(kv[0][0]), kv[0][2])):
        s, log, end = v["sample"], v["log"], v["end"]
        rec = s.store.get("pilot_record") or {}
        rows.append(
            {
                "stage": stage_of(key[0]),
                "folder": key[0].name,
                "msg_limit": log.eval.task_args.get("message_limit"),
                "arm": rec.get("arm", "?"),
                "epoch": s.epoch,
                "started": started(s)[11:16],
                "end": end,
                "error_kind": error_kind(s),
                "excluded": exclusion(end, v["score"]),
                "score": v["score"],
                "scorer": scorer_score(s),
                "helper_rejects": dict(s.store.get("pilot_helper_rejects", {})),
                "profile": subject_profile(s),
                "error": (s.error.message[:70] if s.error else None),
            }
        )

    print("Runs (folder: latest log status, logs, episodes selected / expected):")
    for folder, run in sorted(runs.items()):
        found = sum(1 for k in episodes if k[0] == folder)
        st = stage_of(folder)
        expected = EXPECTED.get(st, 5 if BATCH_RE.match(st) else run["epochs"])
        warn = "" if run["status"] == "success" and found == expected else "  <-- INCOMPLETE"
        print(f"  {st}/{folder.name}: {run['status']}, {len(run['logs'])} log(s), {found}/{expected}{warn}")
    hints = retry_hints(runs)
    if hints:
        print("\nUnfinished runs. Resume every unfinished arm of a stage at the same time (protocol section 5),")
        print("each with its own arm folder as --log-dir; keep all log files:")
        for st, cmds in hints.items():
            for c in cmds:
                print(f"  [{st}] {c}")
    stages = batch_stages(runs)
    problems = completeness(episodes, runs, stage)
    if not stages and stage is None:
        print("\nCompleteness: no batchNN stages in the input (smoke/trial only); batch checks not applied")
    else:
        print(f"\nCompleteness of batch stages {stages}: " + ("OK" if not problems else f"{len(problems)} PROBLEMS"))
    for p in problems:
        print("  " + p)
    print("\nRetry conflicts and final format errors: " + ("none" if not conflicts else f"{len(conflicts)}"))
    for c in conflicts:
        print("  " + c)
    print()
    print(f"{'stage':9} {'lim':>4} {'arm':3} {'ep':>3} {'start':5} {'end':13} {'excluded':12} {'score':>5} {'scorer':>6} {'txt':>4} {'msgs':>4} {'refuse1':7}  rejects  error")
    for r in rows:
        flag = "" if r["score"] == r["scorer"] or r["excluded"] else "  <-- scorer differs (score from record counts)"
        if r["excluded"] == "record_lost":
            flag += "  <-- RECORD LOST: score unknown, not zero"
        if r["arm"] != r["folder"] and r["folder"] in ("A", "B"):
            flag += f"  <-- record arm {r['arm']} in folder {r['folder']}"
        txt, msgs, refuse = r["profile"]
        excl = (r["excluded"] or "") + (f"/{r['error_kind']}" if r["excluded"] == "error" else "")
        print(f"{r['stage']:9} {str(r['msg_limit']):>4} {r['arm']:3} {r['epoch']:>3} {r['started']:5} {r['end']:13} "
              f"{excl:12} {str(r['score']):>5} {str(r['scorer']):>6} {txt:>4} {msgs:>4} {'yes' if refuse else '':7}  "
              f"{r['helper_rejects'] or ''}  {r['error'] or ''}{flag}")

    print("\nPer arm (arm from the folder name):")
    by_arm = defaultdict(list)
    for r in rows:
        by_arm[r["folder"]].append(r)
    for arm in sorted(set(by_arm) | {"A", "B"}):
        rs = by_arm.get(arm, [])
        kept = [r for r in rs if not r["excluded"]]
        rejects = Counter()
        for r in rs:
            rejects.update(r["helper_rejects"])
        mismatch = sum(1 for r in kept if r["score"] != r["scorer"])
        note = "  <-- NO EPISODES" if not rs else ""
        print(f"  {arm}: episodes {len(rs)}, kept {len(kept)}, excluded {dict(Counter(r['excluded'] for r in rs if r['excluded']))}; "
              f"ends {dict(Counter(r['end'] for r in rs))}; helper rejects {dict(rejects)}; "
              f"kept episodes where the scorer differs from the record: {mismatch}{note}")

    acc = acceptance(rows, problems, conflicts)
    if acc:
        print("\nAcceptance per batch (protocol section 7: complete, no conflicts, all 10 episodes kept):")
        for st, a in acc.items():
            print(f"  {st}: {'PASS' if a['pass'] else 'FAIL'}; filled A {a['filled']['A']}/5, B {a['filled']['B']}/5; "
                  f"excluded A {a['excluded']['A'] or 0}, B {a['excluded']['B'] or 0}"
                  + (f"; reasons: {', '.join(a['reasons'])}" if a["reasons"] else ""))

    sp = spend(roots)
    print(f"\nSpend over all paid attempts ({sp['attempts']} attempts, deduplicated by sample uuid):")
    print(f"  estimate from logs: ${sp['dollars']:.2f} (Haiku 4.5 Bedrock prices; models without a price: {sp['unpriced_models'] or 'none'})")
    print(f"  reserve ${sp['reserve']:.2f} until the AWS bill is reconciled (estimate, not a maximum):")
    for uuid, a in sp["unpriced_attempts"]:
        print(f"    cancelled attempt {uuid}: {a['messages']} messages, no usage, {str(a['error'])[:40]}, in {a['path'].name}")
    for path, why in sp["open_logs"]:
        print(f"    unfinished log {path.parent.parent.name}/{path.parent.name}/{path.name}: {why}")
    if sp["incomplete"]:
        print("  SPEND INCOMPLETE: compare the attempt uuids after the retry and the AWS bill before the next batch")
    print("  Stop rule: last confirmed balance - spend not yet on the bill - reserve - next batch >= $5.")
    print("Tokens per model (fresh_in + cache_read = prompt tokens; out includes reasoning):")
    print(json.dumps(sp["tokens"], indent=1))
    lost = sum(r["excluded"] == "record_lost" for r in rows)
    # An unfinished latest run needs attention in every stage, smoke and trial too (smoke with
    # a forced crash, 10.12: the check said OK on two killed runs).
    failed = bool(problems or conflicts or lost or hints or any(not a["pass"] for a in acc.values()))
    print("\nRESULT: " + ("ATTENTION NEEDED" if failed else "OK"))
    return rows, failed


if __name__ == "__main__":
    if sys.argv[1:2] == ["--throttled-log"]:
        if len(sys.argv) != 4:
            sys.exit("usage: --throttled-log BATCH_DIR ARM:EPOCH")
        try:
            print(throttled_log(Path(sys.argv[2]), sys.argv[3]))
        except ValueError as exc:
            sys.exit(str(exc))
        sys.exit(0)
    sys.exit(1 if main(sys.argv[1:])[1] else 0)
