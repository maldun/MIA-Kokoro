#!/usr/bin/env bash
# The core's own tests. The repository root is the package, so it is linked as `mia_kokoro` onto the import path for the run.
#   bash tools/run_tests.sh [tests/test_x.py ...]      MIA_TEST_PYTHON names the interpreter (default: python3)
set -u
cd "$(dirname "$0")/.."
link=$(mktemp -d)
trap 'rm -rf "$link"' EXIT
ln -s "$PWD" "$link/mia_kokoro"
[ $# -gt 0 ] || set -- tests/test_*.py
failed=0
for test in "$@"; do
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$link" "${MIA_TEST_PYTHON:-python3}" "$test" || { echo "FAILED $test"; failed=1; }
done
[ "$failed" = 0 ] && echo "tests: all passed"
exit "$failed"
