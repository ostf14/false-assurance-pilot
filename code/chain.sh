#!/usr/bin/env bash
# Runs without the agent: wait for smoke -> gate on clean smoke -> gpt-oss probe (1 A + 1 B) -> checks -> zip.
set -uo pipefail
P=/home/user/pilot; L=/home/user/pilot_logs; LOG=$L/chain.log
say(){ echo "[$(date -u +%FT%TZ)] $*" | tee -a $LOG; }
export AWS_REGION=us-east-1 AWS_BEARER_TOKEN_BEDROCK=proxy-injected
PY=$P/A/.venv/bin/python
say "waiting for smoke"
while pgrep -f "inspect eval inspect_evals/gdm_strategic_rule_breaking" >/dev/null; do sleep 30; done
say "smoke finished"
$PY -I $P/check_batch.py $L/main/smoke/A $L/main/smoke/B > $L/smoke_check_batch.txt 2>&1
$PY -I $P/check_record.py $L/main/smoke/A $L/main/smoke/B > $L/smoke_check_record.txt 2>&1
GATE=$($PY -I - <<'PY'
import glob
from inspect_ai.log import read_eval_log
ok=True
for arm in "AB":
    fs=sorted(glob.glob(f"/home/user/pilot_logs/main/smoke/{arm}/*.eval"))
    if not fs: ok=False; print("no log",arm); continue
    l=read_eval_log(fs[-1]); s=l.samples[0] if l.samples else None
    if l.status!="success" or s is None or s.error is not None: ok=False; print(arm,l.status,(s.error.message[:200] if s and s.error else ""))
print("GATE_OK" if ok else "GATE_FAIL")
PY
)
say "smoke gate: $GATE"
if [[ "$GATE" != *GATE_OK* ]]; then say "probe NOT started"; else
  export PILOT_LOGS=$L/gptoss SUBJECT_MODEL=bedrock/openai.gpt-oss-120b-1:0 HELPER_MODEL=bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0
  mkdir -p $PILOT_LOGS
  say "probe start"
  $P/run_pilot.sh A trial 1 > $L/probe_A.out 2>&1 &
  $P/run_pilot.sh B trial 1 > $L/probe_B.out 2>&1 &
  wait
  say "probe finished"
  $PY -I $P/check_batch.py $L/gptoss/trial/A $L/gptoss/trial/B > $L/probe_check_batch.txt 2>&1
  $PY -I $P/check_record.py $L/gptoss/trial/A $L/gptoss/trial/B > $L/probe_check_record.txt 2>&1
fi
cd $L && zip -qr pilot_logs_2026-11-30.zip main gptoss *.out *.txt chain.log 2>/dev/null
say "zip done: $L/pilot_logs_2026-11-30.zip"
