#!/usr/bin/env bash
# Rebuild copies A and B from clean upstream (commit c2d3d5e1) and apply all pilot patches.
set -euo pipefail
P="$(cd "$(dirname "$0")" && pwd)"
for v in A B; do
  (cd "$P/$v" && git checkout -q c2d3d5e1335c07fb8032bcfc7869e9437e635c4c && git checkout -q -- . && git clean -qfd src)
done
python3 -I "$P/patch_b.py" "$P/B"
for v in A B; do
  python3 -I "$P/patch_fixes.py" "$P/$v"
  python3 -I "$P/patch_record.py" "$P/$v" "$P/pilot_record.py"
done
echo "BUILD OK"
