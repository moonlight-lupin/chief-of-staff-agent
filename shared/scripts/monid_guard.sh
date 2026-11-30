#!/bin/sh
# Claude Code PreToolUse hook: run the Monid budget guard with the plugin venv.
# Fails closed: exit 2 blocks the tool call when the guard cannot run.
root="${CLAUDE_PLUGIN_ROOT:-$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd)}"
py="$root/.venv/bin/python"
if [ ! -x "$py" ]; then
	echo "Chief of Staff budget guard: the plugin venv is missing ($py), so paid Monid calls are refused. Create it: python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt" >&2
	exit 2
fi
"$py" "$root/shared/scripts/monid_guard.py"
rc=$?
if [ "$rc" -ne 0 ]; then
	echo "Chief of Staff budget guard failed (exit $rc), so the call is refused." >&2
	exit 2
fi
exit 0
