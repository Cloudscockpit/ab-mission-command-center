#!/usr/bin/env sh
# Claude Code hook shim: find Python 3.9+ and hand the payload to cli_hook.py.
#   run-hook.sh pre|post
# Fails CLOSED: with no usable Python, or if cli_hook.py crashes, a pre-tool
# payload that mentions openshell (any case) gets an "ask" instead of running.
#
# Relevance gate: the guard acts only on commands that name openshell or run an
# encoded PowerShell payload (openshell.py: mentions_openshell, ENCODED) and
# allows everything else; the audit logs only openshell calls. The shim runs the
# same two tests first, each a superset of the guard's, and returns at once for
# any other command without starting Python. It reads only the command text, not
# PATH, so a skipped command is always one the guard would have allowed.

dir=$(cd "$(dirname "$0")" && pwd)
payload=$(cat)

# The guard's view, any case: quotes, cmd.exe ^ and PowerShell ` escapes and
# backslashes removed, so op''enshell, open^shell and open`shell all count.
mentions_openshell() {
  printf '%s' "$payload" | tr -d "\"'^\`\\\\" | grep -qi openshell
}

# Broader than the guard's ENCODED: pwsh or powershell, then -e, -ec, -enc or
# -encodedcommand (or /e...) anywhere later in the payload.
runs_encoded_powershell() {
  printf '%s' "$payload" | grep -qiE '(pwsh|powershell).*[-/]e(c|nc|ncodedcommand)?([^a-z0-9_]|$)'
}

mentions_openshell || runs_encoded_powershell || exit 0

ask() {
  if [ "$1" = pre ] && mentions_openshell; then
    printf '%s\n' "{\"hookSpecificOutput\":{\"hookEventName\":\"PreToolUse\",\"permissionDecision\":\"ask\",\"permissionDecisionReason\":\"$2\"}}"
  fi
  exit 0
}

for py in python3 python py; do
  if command -v "$py" >/dev/null 2>&1 &&
     "$py" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
    if printf '%s' "$payload" | "$py" "$dir/cli_hook.py" --cli claude --event "$1"; then
      exit 0
    fi
    ask "$1" "The OpenShell guard crashed and this command mentions openshell. Review it manually before allowing."
  fi
done

ask "$1" "The OpenShell guard could not run (Python 3.9+ is unavailable) and this command mentions openshell. Review it manually before allowing."
