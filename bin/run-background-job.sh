#!/bin/sh
# Run a Python job in the background, independent of Ferguson's session.
# Usage: run-background-job.sh <job-name> <python-script> [args...]
#
# Example:
#   run-background-job.sh reviewer python3 /home/node/ferguson/bin/classification_reviewer.py --input outbox/file.csv ...
#
# The job runs detached. Ferguson can check status via:
#   cat /tmp/job-<name>-status.json
#   tail -20 /tmp/job-<name>.log
set -eu

if [ $# -lt 2 ]; then
  echo '{"error": "Usage: run-background-job.sh <job-name> <command> [args...]"}'
  exit 1
fi

JOB_NAME="$1"
shift
LOG="/tmp/job-${JOB_NAME}.log"
PID_FILE="/tmp/job-${JOB_NAME}.pid"
STATUS_FILE="/tmp/job-${JOB_NAME}-status.json"

# Check if already running
if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  PID=$(cat "$PID_FILE")
  echo "{\"status\": \"already_running\", \"pid\": $PID, \"log\": \"$LOG\", \"statusFile\": \"$STATUS_FILE\"}"
  exit 0
fi

# Write initial status
cat > "$STATUS_FILE" << STATUSEOF
{"status": "running", "startedAt": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "jobName": "$JOB_NAME", "log": "$LOG"}
STATUSEOF

# Launch in background
(
  "$@" >> "$LOG" 2>&1
  EXIT_CODE=$?
  if [ $EXIT_CODE -eq 0 ]; then
    cat > "$STATUS_FILE" << DONEEOF
{"status": "completed", "exitCode": 0, "finishedAt": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "jobName": "$JOB_NAME", "log": "$LOG"}
DONEEOF
  else
    cat > "$STATUS_FILE" << FAILEOF
{"status": "failed", "exitCode": $EXIT_CODE, "finishedAt": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "jobName": "$JOB_NAME", "log": "$LOG"}
FAILEOF
  fi
  rm -f "$PID_FILE"
) &

BG_PID=$!
echo "$BG_PID" > "$PID_FILE"
echo "{\"status\": \"started\", \"pid\": $BG_PID, \"log\": \"$LOG\", \"statusFile\": \"$STATUS_FILE\"}"
