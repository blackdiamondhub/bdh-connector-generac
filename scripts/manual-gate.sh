#!/bin/sh
# Release gate (plan §8.1): publish only when the owner's manual references are explicitly verified.
#
# Fails when the references file is missing, still says "Status: pending", lacks the exact
# "**Status: verified.**" marker, names no manual edition, or has a row not checked ("| no |").
# Used by .github/workflows/release.yml; pinned by generac/tests/test_release_gate.py.
set -u
refs="${1:-generac/connector/knowledge/manual-refs.md}"

fail() {
  echo "::error file=$refs::$1"
  exit 1
}

[ -f "$refs" ] || fail "Owner's manual references are missing; fill them in before releasing."
grep -qi 'Status: pending' "$refs" && fail "Owner's manual references are pending; fill them in before releasing."
grep -qF '**Status: verified.**' "$refs" || fail "Owner's manual references lack the '**Status: verified.**' marker."
grep -qE '^Manual edition: .*Part No\. [A-Za-z0-9]+' "$refs" || fail "Owner's manual references name no manual edition."
grep -qiE '\|[[:space:]]*no[[:space:]]*\|[[:space:]]*$' "$refs" && fail "An owner's manual reference is not checked."
# Every table row (after the header) has a page and ends in "| yes |".
awk -F'|' '
  /^\| / && !/---/ { n++; if (n == 1) next; rows++
    page = $4; ok = $5; gsub(/^[ \t]+|[ \t]+$/, "", page); gsub(/^[ \t]+|[ \t]+$/, "", ok)
    if (page == "" || ok != "yes") bad = 1 }
  END { exit (bad || rows == 0) ? 1 : 0 }' "$refs" || fail "Every owner's manual reference needs a page and 'yes'."
echo "owner's manual references verified"
exit 0
