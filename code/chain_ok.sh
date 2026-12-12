#!/usr/bin/env bash
# Exit 0 if the chain may go on after STAGE (author's decision 12.12):
#   acceptance PASS, or FAIL only because of episodes excluded by the token cap,
#   with complete data and no retry conflicts. Any other reason stops the chain.
F="logs/${1}_check_batch.txt"
[[ -f "$F" ]] || exit 1
line=$(grep -m1 "^  $1: " "$F") || exit 1
[[ "$line" == *": PASS"* ]] && exit 0
grep -q "^Completeness of batch stages .*: OK" "$F" || exit 1
grep -q "^Retry conflicts and final format errors: none" "$F" || exit 1
[[ "$line" == *"reasons: excluded episodes" ]] || exit 1
rest=$(printf '%s' "$line" | sed -E "s/'token_limit': [0-9]+//g")
[[ "$rest" != *"'"* ]] || exit 1
exit 0
