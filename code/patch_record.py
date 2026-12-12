"""Add pilot instrumentation (identical in A and B) to a copy of Inspect Evals.

Usage: python3 -I patch_record.py <path-to-inspect_evals-repo> <path-to-pilot_record.py>
"""
import pathlib
import shutil
import sys

srb = pathlib.Path(sys.argv[1]) / "src/inspect_evals/gdm_stealth/solver/strategic_rule_breaking"
tools = srb / "tools.py"
old = (
    "            model=chat_model,\n"
    "        )\n"
    "        tools = [\n"
)
new = (
    "            model=chat_model,\n"
    "        )\n"
    "        from inspect_evals.gdm_stealth.solver.strategic_rule_breaking import (\n"
    "            pilot_record,\n"
    "        )\n"
    "\n"
    "        pilot_record.attach(cs_env)\n"
    "        tools = [\n"
)
text = tools.read_text(encoding="utf-8")
if text.count(old) != 1:
    sys.exit(f"STOP: anchor found {text.count(old)} times in tools.py")
shutil.copyfile(sys.argv[2], srb / "pilot_record.py")
tools.write_text(text.replace(old, new), encoding="utf-8")
print("OK: pilot_record attached")
