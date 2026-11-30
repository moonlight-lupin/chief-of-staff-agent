#!/usr/bin/env python3
"""Claude Code PreToolUse guard for the plugin's own Monid connection.

The plugin's ``.mcp.json`` adds Monid's MCP server. Its ``monid_run`` spends
money, so on that connection every call must carry the limits of an open
budget reservation (docs/MONID.md):

* ``idempotencyKey`` names an open reservation on a still-valid, unexhausted,
  USD ``monid`` envelope of this install (``spend.monid_run_args``);
* ``maxCost`` is present, a finite non-negative number, and no higher than
  that reservation's estimate;
* ``endpoint`` and ``tag`` are present and exactly what the reservation
  carries: the run must go to the reserved endpoint and be tagged with the
  reservation's envelope, or it is denied.

Anything else is denied before the call reaches Monid. Errors deny too: the
guard fails closed. It governs only the plugin-bundled server
(``mcp__plugin_chief-of-staff_monid__*``); a Monid server the user added
themselves is theirs to govern.

Findings 2026-11-30 (private field report): float('NaN') slipped through the
old ceiling check (NaN compares False) and negative values slipped under it;
the endpoint and tag were never compared. Both fixed here and pinned in
tests/test_monid_guard_findings_v102.py.
"""
from __future__ import annotations

import json
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

GUARDED_TOOLS = frozenset({"mcp__plugin_chief-of-staff_monid__monid_run"})


def _dec_display(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text or "0"


def _max_cost_deny(cap_raw: Any, reserved: Decimal) -> str | None:
    """Deny text for an invalid or over-reserved ``maxCost``; None when it passes.

    Money parses as a Decimal and must be finite, at least zero, and within
    the reservation's estimate. The ceiling is exact: the reserved value is
    already provider-rounded by ``spend.reserve``, so any submitted value above
    it is refused — including the +1e-9 window the earlier comparison allowed.
    """
    if cap_raw is None or (isinstance(cap_raw, str) and not cap_raw.strip()):
        return f"monid_run needs maxCost (at most {_dec_display(reserved)} USD, the reserved estimate)."
    if isinstance(cap_raw, bool):
        return "maxCost must be a number (true/false are not money)."
    text = str(cap_raw) if isinstance(cap_raw, (int, float)) else str(cap_raw).strip()
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError, TypeError):
        return "maxCost must be a number."
    if not value.is_finite():
        return "maxCost must be a finite number (NaN and infinities are refused)."
    if value < 0:
        return f"maxCost cannot be negative (got {value})."
    if value > reserved:
        return (f"maxCost {cap_raw} is above the reserved {_dec_display(reserved)} USD; reserve more "
                f"or lower maxCost.")
    return None


def check(config: Any, tool_name: str, tool_input: Mapping[str, Any]) -> str | None:
    """None to let the call through to the normal permission flow; else why it is denied."""
    if tool_name not in GUARDED_TOOLS:
        return None
    if config is None:
        return ("Chief of Staff isn't set up here, so paid Monid calls on its connection are refused. "
                "Set up budgets first (docs/MONID.md).")
    import spend

    # Reservation id must be exact: a padded variant would be transmitted to
    # Monid as a *different* idempotency key and unlock repeated paid runs.
    key = tool_input.get("idempotencyKey")
    if not isinstance(key, str) or not key:
        return ("monid_run needs idempotencyKey set to an open spend reservation: spend.py reserve, then "
                "spend.py run-args --reservation <id> (docs/MONID.md).")
    try:
        limits = spend.monid_run_args(config, key)
    except spend.SpendError as exc:
        return f"no open, spendable reservation {key}: {exc}. Reserve again within an approved envelope."

    mcp = limits["mcp"] if isinstance(limits.get("mcp"), Mapping) else {}
    deny = _max_cost_deny(tool_input.get("maxCost"), Decimal(str(mcp.get("maxCost") or "0")))
    if deny:
        return deny

    # The run must go where the reservation says: exact endpoint and tag,
    # absence included (measured finding 2026-11-30 — neither was compared).
    # Comparison is exact, without stripping: a padded or cased variant is a
    # different target and is denied.
    endpoint = str(limits.get("endpoint") or "")
    submitted_endpoint = tool_input.get("endpoint")
    if not isinstance(submitted_endpoint, str):
        return (f"monid_run must carry the reserved endpoint '{endpoint}' as a string — spend.py "
                f"run-args --reservation {key} prints the exact arguments.")
    if submitted_endpoint != endpoint:
        return (f"endpoint '{submitted_endpoint}' does not exactly match the reserved endpoint "
                f"'{endpoint}'; release this reservation and reserve the run you mean to make.")
    tag = str(mcp.get("tag") or "")
    submitted_tag = tool_input.get("tag")
    if not isinstance(submitted_tag, str):
        return (f"monid_run must carry the reservation's tag '{tag}' as a string (the envelope id, so "
                f"the run is findable and billed to that budget).")
    if submitted_tag != tag:
        return (f"tag '{submitted_tag}' does not exactly match the reservation's envelope tag '{tag}'.")

    # Provider binding (2026-11-30 field feedback round 2): a reservation may or
    # may not carry a bound provider slug. Unbound (legacy) reservations are
    # refused fail-closed — re-reserve with --provider-slug. Bound ones match
    # exactly, absence and type included.
    submitted_provider = tool_input.get("provider")
    if not isinstance(submitted_provider, str) or not submitted_provider:
        bound = mcp.get("provider")
        if bound:
            return (f"monid_run must carry provider '{bound}' (bound into the reservation; spend.py "
                    f"run-args --reservation {key} prints the exact arguments).")
        return ("this reservation has no bound provider — re-reserve it with "
                "spend.py reserve --provider-slug <slug from monid_inspect>, then submit that provider.")
    if not mcp.get("provider"):
        return ("this reservation was reserved without a bound provider slug (pre-0.10.5): re-reserve "
                "with spend.py reserve --provider-slug <slug from monid_inspect> and use the new key.")
    if submitted_provider != mcp["provider"]:
        return (f"provider '{submitted_provider}' does not match the bound provider '{mcp['provider']}'.")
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
