#!/usr/bin/env bash
# Run one of the repo's PASS/FAIL test scripts and decide the CI result.
#
#   bash .github/scripts/run-suite.sh <name> <command...>
#
# Several suites print PASS/FAIL lines but always exit 0, so the exit code
# alone is not enough. The step fails when the command exits non-zero, prints
# any line starting with "FAIL", or prints no "PASS" line at all. The full
# output is kept in $SUITE_LOG_DIR/<name>.log and the counts are added to the
# job summary.
set -uo pipefail

name=$1
shift
log_dir=${SUITE_LOG_DIR:-${RUNNER_TEMP:-/tmp}/suite-logs}
mkdir -p "$log_dir"
log="$log_dir/$name.log"

started=$(date +%s)
"$@" 2>&1 | tee "$log"
code=${PIPESTATUS[0]}
seconds=$(( $(date +%s) - started ))

passed=$(grep -c '^PASS' "$log" || true)
failed=$(grep -c '^FAIL' "$log" || true)

if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  {
    echo "| Suite | Passed | Failed | Exit code | Seconds |"
    echo "|---|---|---|---|---|"
    echo "| \`$name\` | $passed | $failed | $code | $seconds |"
  } >> "$GITHUB_STEP_SUMMARY"
fi
echo "== $name: $passed passed, $failed failed, exit code $code, ${seconds}s"

if [ "$failed" -ne 0 ]; then
  echo "::group::Failed checks in $name"
  grep '^FAIL' "$log"
  echo "::endgroup::"
fi
if [ "$code" -ne 0 ] || [ "$failed" -ne 0 ] || [ "$passed" -eq 0 ]; then
  echo "::error title=$name::$failed failed check(s), exit code $code"
  exit 1
fi
