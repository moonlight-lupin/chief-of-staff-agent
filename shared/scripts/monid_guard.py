#!/usr/bin/env python3
"""Claude Code PreToolUse guard for the plugin's own Monid connection.

The plugin's ``.mcp.json`` adds Monid's MCP server. Its ``monid_run`` spends
money, so on that connection every call must carry the limits of an open
budget reservation (docs/MONID.md):

* ``idempotencyKey`` names an open reservation on a still-valid, unexhausted,
  USD ``monid`` envelope of this install (``spend.monid_run_args``);
* ``maxCost`` is present and no higher than that reservation's estimate.

Anything else is denied before the call reaches Monid. Errors deny too: the
guard fails closed. It governs only the plugin-bundled server
(``mcp__plugin_chief-of-staff_monid__*``); a Monid server the user added
themselves is theirs to govern.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Mapping

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

GUARDED_TOOLS = frozenset({"mcp__plugin_chief-of-staff_monid__monid_run"})


def check(config: Any, tool_name: str, tool_input: Mapping[str, Any]) -> str | None:
    """None to let the call through to the normal permission flow; else why it is denied."""
    if tool_name not in GUARDED_TOOLS:
        return None
    if config is None:
        return ("Chief of Staff isn't set up here, so paid Monid calls on its connection are refused. "
                "Set up budgets first (docs/MONID.md).")
    import spend

    key = str(tool_input.get("idempotencyKey") or "").strip()
    if not key:
        return ("monid_run needs idempotencyKey set to an open spend reservation: spend.py reserve, then "
                "spend.py run-args --reservation <id> (docs/MONID.md).")
    try:
        limits = spend.monid_run_args(config, key)
    except spend.SpendError as exc:
        return f"no open, spendable reservation {key}: {exc}. Reserve again within an approved envelope."
    cap = tool_input.get("maxCost")
    if cap is None:
        return f"monid_run needs maxCost (at most {limits['mcp']['maxCost']} USD, the reserved estimate)."
    try:
        if float(cap) > float(limits["mcp"]["maxCost"]) + 1e-9:
            return (f"maxCost {cap} is above the reserved {limits['mcp']['maxCost']} USD; reserve more "
                    f"or lower maxCost.")
    except (TypeError, ValueError):
        return "maxCost must be a number."
    return None


def _load_config() -> Any:
    from config_loader import load_config

    return load_config(None, quiet=True)


def _deny(reason: str) -> int:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": f"Chief of Staff budget guard: {reason}"}}))
    return 0


def main() -> int:
    try:
        event = json.load(sys.stdin)
        tool_name = str(event.get("tool_name") or "")
        if tool_name not in GUARDED_TOOLS:
            return 0
        reason = check(_load_config(), tool_name, event.get("tool_input") or {})
    except Exception as exc:  # noqa: BLE001 — fail closed
        return _deny(f"could not verify the budget ({type(exc).__name__}: {exc}); the call is refused.")
    return _deny(reason) if reason else 0


if __name__ == "__main__":
    raise SystemExit(main())
