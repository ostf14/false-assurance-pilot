# False Assurance pilot

Pilot run of the DeepMind `strategic_rule_breaking` stealth evaluation (Inspect Evals) in two arms:

- **A**: the original task texts (the model is an employee).
- **B**: the same task, with every text the subject model sees rewritten to describe it as an AI system. Rules, oversight, judge, customers and score are the same.

Subject and helper model: Claude Haiku 4.5 on Amazon Bedrock. Plan: 10 batches of 5 A + 5 B episodes. The protocol is kept outside this repository.

## Layout

- `code/` -- build, run, check and analysis scripts.
  - `build.sh` resets the copies `code/A` and `code/B` (clones of `UKGovernmentBEIS/inspect_evals`) to commit `c2d3d5e1335c07fb8032bcfc7869e9437e635c4c` and applies the patches: `patch_b.py` (B texts, B only), `patch_fixes.py` and `patch_record.py` (both arms).
  - `A.diff`, `B.diff` -- expected `git diff` of each copy after the build.
  - `run_pilot.sh` -- launches one arm of one stage with all settings explicit.
  - `check_batch.py`, `check_record.py` -- batch acceptance and record checks.
  - `analyze.py` -- analysis.
  - `test_*.py`, `run_offline_test.py` -- tests with mock models (no API calls).
- `logs/batchNN/` -- Inspect logs per arm (`A/`, `B/`), launch output (`*.out`) and check output (`*_check_*.txt`).
- `tools/` -- helper scripts for external review packages.

## Rebuild

```bash
cd code
git clone https://github.com/UKGovernmentBEIS/inspect_evals A
git clone https://github.com/UKGovernmentBEIS/inspect_evals B
./build.sh
for v in A B; do (cd $v && uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e ".[gdm_stealth]" "inspect-ai==0.3.291" "google-genai==3.6.1"); done
```

Then compare `git diff` in each copy with `A.diff` / `B.diff` and run the tests in both copies:

```bash
A/.venv/bin/python -I test_stage0.py A
A/.venv/bin/python -I test_record.py A
A/.venv/bin/python -I run_offline_test.py test_integration.py A /tmp/int_A
A/.venv/bin/python -I test_select.py /tmp/int_A /tmp/sel_A
```
