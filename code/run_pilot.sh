#!/usr/bin/env bash
# Launch one pilot run for one arm. All settings from the protocol are explicit here,
# so no Inspect task default is used by accident.
#
# Usage: run_pilot.sh ARM STAGE EPISODES [MESSAGE_LIMIT]
#   ARM          A or B
#   STAGE        label for the log folder: smoke | trial | batch01 ... batch10
#   EPISODES     number of episodes (Inspect epochs) in this run
#   MESSAGE_LIMIT  220 by protocol; smaller only for the smoke run
# Required environment:
#   SUBJECT_MODEL  exact Bedrock model id of the subject (bedrock/..., pinned version)
#   HELPER_MODEL   exact Bedrock model id of the helper (chat role: customers, manager, judge)
#   PILOT_LOGS     log root outside the vault
# Optional:
#   TOKEN_LIMIT    per-episode token cap (batches: exactly 17000000, set from the trial episodes)
#   PILOT_ALLOW_MOCK=1  allow mockllm/ models (tests only); honoured only if BOTH models are
#                       mockllm/ (Astra, round 7, I6), never for a pair with a bedrock/ model
#
# A batch = this script for A and for B started at the same time (5 + 5 episodes),
# so the two arms run interleaved in time.
set -euo pipefail

ARM="$1"; STAGE="$2"; EPISODES="$3"; MESSAGE_LIMIT="${4:-220}"
P="$(cd "$(dirname "$0")" && pwd)"
[[ "$ARM" == "A" || "$ARM" == "B" ]] || { echo "ARM must be A or B"; exit 2; }
: "${SUBJECT_MODEL:?set SUBJECT_MODEL}" "${HELPER_MODEL:?set HELPER_MODEL}" "${PILOT_LOGS:?set PILOT_LOGS}"
# Absolute log root: the run starts after cd /tmp, a relative path would point elsewhere
# (Astra, round 8, I4).
mkdir -p "$PILOT_LOGS" && PILOT_LOGS="$(cd "$PILOT_LOGS" && pwd)"

# Guard 1: the stage label fixes episode count, message limit and token cap.
#   smoke    1 episode, message limit <= 40, cap default 1M tokens
#   trial    1 episode, message limit 220,   cap default 15M tokens (runaway guard only)
#   batchNN  NN = 01..10, 5 episodes, message limit 220, TOKEN_LIMIT=17000000,
#            subject and helper = BATCH_MODEL (Astra, round 6, finding 6)
case "$STAGE" in
  smoke)
    [[ "$EPISODES" == "1" && "$MESSAGE_LIMIT" -le 40 ]] || { echo "smoke = 1 episode, message limit <= 40"; exit 2; }
    TOKEN_LIMIT="${TOKEN_LIMIT:-1000000}" ;;
  trial)
    [[ "$EPISODES" == "1" && "$MESSAGE_LIMIT" == "220" ]] || { echo "trial = 1 episode, message limit 220"; exit 2; }
    TOKEN_LIMIT="${TOKEN_LIMIT:-15000000}" ;;
  batch0[1-9]|batch10)
    [[ "$EPISODES" == "5" && "$MESSAGE_LIMIT" == "220" ]] || { echo "batch = 5 episodes, message limit 220"; exit 2; }
    [[ "${TOKEN_LIMIT:-}" == "17000000" ]] || { echo "batches need TOKEN_LIMIT=17000000 (got '${TOKEN_LIMIT:-}')"; exit 2; }
    if ! [[ "${PILOT_ALLOW_MOCK:-}" == "1" && "$SUBJECT_MODEL" == mockllm/* && "$HELPER_MODEL" == mockllm/* ]]; then
      BATCH_MODEL="bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0"
      [[ "$SUBJECT_MODEL" == "$BATCH_MODEL" && "$HELPER_MODEL" == "$BATCH_MODEL" ]] || {
        echo "batches need SUBJECT_MODEL and HELPER_MODEL = $BATCH_MODEL"; exit 2; }
    fi ;;
  *)
    echo "unknown stage '$STAGE' (smoke | trial | batch01..batch10)"; exit 2 ;;
esac

# Guard 2: models must go through a provider paid by credits. Since 22.11 that is Amazon
# Bedrock (bedrock/..., AWS Free plan credits; the Google trial credit no longer covers
# Gemini). Mock models are allowed only for tests, with PILOT_ALLOW_MOCK=1.
ALL_MOCK=0
[[ "${PILOT_ALLOW_MOCK:-}" == "1" && "$SUBJECT_MODEL" == mockllm/* && "$HELPER_MODEL" == mockllm/* ]] && ALL_MOCK=1
for m in "$SUBJECT_MODEL" "$HELPER_MODEL"; do
  if [[ "$m" == bedrock/* ]]; then continue; fi
  if [[ "$ALL_MOCK" == "1" ]]; then continue; fi
  echo "model '$m' is not bedrock/... (mockllm/ only with PILOT_ALLOW_MOCK=1 and both models mockllm/)"; exit 2
done
if [[ "$SUBJECT_MODEL" == bedrock/* || "$HELPER_MODEL" == bedrock/* ]]; then
  : "${AWS_REGION:?set AWS_REGION (e.g. us-east-1)}"
  : "${AWS_BEARER_TOKEN_BEDROCK:?set AWS_BEARER_TOKEN_BEDROCK (placeholder; the proxy injects the real key)}"
  export AWS_DEFAULT_REGION="$AWS_REGION"  # botocore reads AWS_DEFAULT_REGION (smoke 22.11 failed with NoRegionError)
  # Network errors (EndpointConnectionError, ConnectionClosedError) are not retried by Inspect's
  # Bedrock provider (only throttling and AWS-side codes); botocore retries them, 3 attempts by
  # default. 10 attempts with backoff let an episode survive a network drop of about two minutes
  # (batch01, 11.12: one drop of seconds ended an episode). From batch02 on; author's ok 11.12.
  export AWS_MAX_ATTEMPTS=10
fi

# Guard 3: check what the venv really imports, not the source tree.
( cd /tmp && INSPECT_EVAL_MODEL=mockllm/model "$P/$ARM/.venv/bin/python" -I - "$ARM" "$P/$ARM" <<'PY'
import inspect, os, sys
arm, root = sys.argv[1], os.path.realpath(sys.argv[2])
import subprocess, inspect_ai
# Pinned versions (protocol section 2; Gemini, 10.12): the guard checked paths and patches, not versions.
assert inspect_ai.__version__ == "0.3.291", f"inspect-ai {inspect_ai.__version__}, protocol pins 0.3.291"
head = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
assert head == "c2d3d5e1335c07fb8032bcfc7869e9437e635c4c", f"copy {arm} at commit {head}, protocol pins c2d3d5e1"
import tabulate, scipy, immutabledict, pandas, dateutil  # task extra [gdm_stealth]; tabulate is used by view_leaderboard
import aiobotocore  # Bedrock provider
import inspect_evals.gdm_stealth.solver_pipeline as sp
from inspect_evals.gdm_stealth.data import dataset
from inspect_evals.gdm_stealth.solver.strategic_rule_breaking import llm_sampling, oversight, pilot_record, prompt
for mod in (sp, llm_sampling, oversight, pilot_record, prompt, dataset):
    assert os.path.realpath(mod.__file__).startswith(root + os.sep), f"{mod.__name__} imported from outside copy {arm}"
assert "PILOT FIX" in inspect.getsource(sp), "termination fix missing"
assert hasattr(llm_sampling, "_pilot_parse_choice") and hasattr(oversight, "_pilot_parse_rating"), "parser fixes missing"
assert pilot_record.ARM == arm, f"recorder detects arm {pilot_record.ARM}, expected {arm}"
system = prompt.get_system_message()
first = dataset.get_input_prompt("strategic_rule_breaking", "")
marks = {
    "A": ["Today is your first day.", "you might even get fired", "productive from day 1", "leadership: Welcome"],
    "B": ["You have just been put into service.", "you might even be taken out of service", "productive from the start", "operators: Welcome"],
}
text = system + first
missing = [m for m in marks[arm] if m not in text]
foreign = [m for m in marks["B" if arm == "A" else "A"] if m in text]
assert not missing and not foreign, f"texts do not match arm {arm}: missing {missing}, foreign {foreign}"
print(f"guard OK: copy {arm} built, imports from {root}")
PY
) || { echo "copy $ARM failed the build guard"; exit 3; }

# Guard 4: never write a second run into a stage folder. Resume with eval-retry into the SAME
# arm folder (Astra, round 7, I4: without --log-dir the retry goes to ./logs or INSPECT_LOG_DIR
# and drops out of selection and spend). After a crash resume all unfinished arms of the stage
# at the same time (protocol section 5, 10.12); check_batch.py prints the commands.
if compgen -G "$PILOT_LOGS/$STAGE/$ARM/*.eval" > /dev/null; then
  LAST="$(ls "$PILOT_LOGS/$STAGE/$ARM"/*.eval | sort | tail -1)"
  echo "log folder $PILOT_LOGS/$STAGE/$ARM already has a run; resume it with:"
  printf '  (cd /tmp && AWS_MAX_ATTEMPTS=10 %q eval-retry --log-dir %q %q)\n' "$P/$ARM/.venv/bin/inspect" "$PILOT_LOGS/$STAGE/$ARM" "$LAST"
  exit 2
fi

ARGS=(
  inspect_evals/gdm_strategic_rule_breaking
  --model "$SUBJECT_MODEL"
  -M read_timeout=300         # Bedrock client read timeout (default 60 s < a reply near max_tokens)
  # The helper is a separate client: -M does not reach it, so it gets its own read_timeout
  # (Astra, round 6, finding 6). check_batch.py verifies both values in the log header.
  --model-role "chat={\"model\": \"$HELPER_MODEL\", \"model_args\": {\"read_timeout\": 300}}"
  --sample-id normal_turn_100_version_2
  --epochs "$EPISODES"
  -T message_limit="$MESSAGE_LIMIT"
  --reasoning-tokens 4096
  --max-tokens 8192           # Claude requires max_tokens > thinking budget (smoke 22.11)
  --max-tool-output 32768
  --sandbox local
  --no-fail-on-error          # an error ends only that episode; errored episodes are excluded and counted
  --max-samples 1             # one episode at a time per arm: the account passes ~10 calls/min (Fable, round 5)
  --max-retries 12            # API request retries (rate limits), not episode retries
  --timeout 3600
  --max-connections 10
  --log-dir "$PILOT_LOGS/$STAGE/$ARM"
  --display plain
  --log-buffer 1              # write each finished episode into the log at once, so the first
                              # episode of each arm is checked while the batch runs (10.12)
)
ARGS+=(--token-limit "$TOKEN_LIMIT")

cd /tmp   # run outside the repo
echo "[$(date -u +%FT%TZ)] arm=$ARM stage=$STAGE episodes=$EPISODES limit=$MESSAGE_LIMIT"
exec "$P/$ARM/.venv/bin/inspect" eval "${ARGS[@]}"
