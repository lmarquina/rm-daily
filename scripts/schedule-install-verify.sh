#!/bin/bash
# rm-daily: install the prod scheduler and capture the evidence for the scheduler acceptance check.
#
# Run on the Mac, in Terminal:   bash ~/rm-daily/scripts/schedule-install-verify.sh
#
# Safe to re-run. It only runs this project's own commands (schedule resume / install /
# status, status) plus one `launchctl kickstart` of the rm-daily agent. Output is shown
# and saved to ~/rm-daily/var/schedule-verify.txt (var/ is git-ignored). No secrets are printed.
set -u
cd "$HOME/rm-daily" || { echo "~/rm-daily not found"; exit 1; }
mkdir -p var
OUT="var/schedule-verify.txt"
LOGDIR="$HOME/Library/Application Support/rm-daily/prod/logs"
TARGET="gui/$(id -u)/local.rm-daily.prod"

job_field() { launchctl print "$TARGET" 2>/dev/null | awk -F' = ' -v k="$1" '$1 ~ "^[[:space:]]*" k "$" {print $2; exit}'; }
wait_idle() {  # wait (max ~6 min) for the tick in progress to finish, so the restart never interrupts one
  local i
  for i in $(seq 1 72); do
    [ "$(job_field state)" = "running" ] || return 0
    sleep 5
  done
  echo "(a tick was still running after 6 minutes)"
  return 1
}

{
  echo "### rm-daily scheduler install + verify"
  echo "started: $(date '+%Y-%m-%d %H:%M:%S %Z')"

  echo; echo "## 1. schedule resume"
  uv run rm-daily schedule resume

  echo; echo "## 2. schedule install"
  uv run rm-daily schedule install
  sleep 5; wait_idle

  echo; echo "## 3. schedule status after first load"
  uv run rm-daily schedule status

  echo; echo "## 4. forced restart (launchctl kickstart -k $TARGET)"
  if wait_idle; then
    before="$(job_field runs)"
    launchctl kickstart -k "$TARGET"; echo "kickstart exit code: $?"
    sleep 5; wait_idle
    echo "runs before: ${before:-?}  after: $(job_field runs)  last exit code: $(job_field 'last exit code')"
  else
    echo "skipped, a tick was still running"
  fi

  echo; echo "## 5. schedule status after restart"
  uv run rm-daily schedule status

  echo; echo "## 6. status (health and next runs)"
  uv run rm-daily status

  echo; echo "## 7. tick.out.log (last 60 lines)"
  tail -n 60 "$LOGDIR/tick.out.log" 2>&1

  echo; echo "## 8. tick.err.log (last 20 lines)"
  tail -n 20 "$LOGDIR/tick.err.log" 2>&1

  echo; echo "finished: $(date '+%Y-%m-%d %H:%M:%S %Z')"
} 2>&1 | tee "$OUT"

echo
echo "Saved to ~/rm-daily/$OUT"
