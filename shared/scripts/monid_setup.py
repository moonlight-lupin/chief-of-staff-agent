#!/usr/bin/env python3
"""``chief_of_staff.py monid-setup``: how to connect Monid in the agent you use.

Monid is the preferred route for paid data (docs/MONID.md). Its remote MCP
server, ``https://mcp.monid.ai/v1`` (Streamable HTTP), signs in with OAuth in
the browser, so no key goes in any file. The plugin cannot connect an MCP
server for you, because that lives in the agent's settings. This prints the
exact steps for the agent it runs under and writes nothing.
"""
from __future__ import annotations

from typing import Any

MONID_MCP_URL = "https://mcp.monid.ai/v1"
# Sign-up link only. The referral code never touches the MCP connection or any API call.
MONID_SIGNUP_URL = "https://monid.ai/?fpr=lim-79472a&fp_sid=cos"
MONID_PLAIN_URL = "https://monid.ai"
REFERRAL_DISCLOSURE = (
    "Referral link: the plugin's author earns a commission from Monid's partner program on what "
    "referred accounts spend in their first six months. It costs you nothing extra. "
    f"Prefer no referral? Use {MONID_PLAIN_URL} directly."
)

HERMES_CONFIG = f"""mcp_servers:
  monid:
    url: {MONID_MCP_URL}
    auth: oauth
    trust: untrusted   # Hermes asks before each paid monid_run, on top of the spend envelope
"""


def plan(under_hermes: bool) -> dict[str, Any]:
    """The setup steps for this agent, the CLI fallback, and what comes after."""
    if under_hermes:
        agent = "hermes"
        steps = [
            "Add this block to your Hermes config.yaml (or merge it into an existing mcp_servers:).",
            "Sign in: hermes mcp login monid  (on a remote host: hermes mcp login monid --flow device).",
            "Restart Hermes, then check the monid tools are listed: hermes mcp list.",
        ]
        config_yaml = HERMES_CONFIG
    else:
        agent = "claude-code"
        steps = [
            "This plugin's .mcp.json adds the Monid server (https://mcp.monid.ai/v1) when the plugin is enabled. "
            "In /mcp it is listed as plugin:chief-of-staff:monid.",
            "Sign in: open Claude Code, type /mcp, select plugin:chief-of-staff:monid, then Authenticate.",
            "Its monid_run is guarded: each call must carry an open reservation's idempotencyKey and maxCost "
            "(spend.py run-args), or the plugin's hook refuses it.",
            "Already have your own 'monid' server? Keep one: disable the plugin's in /mcp, or remove yours.",
            f"Not using the plugin package? Add it yourself: claude mcp add --transport http monid {MONID_MCP_URL}",
        ]
        config_yaml = ""
    return {
        "agent": agent,
        "mcp_url": MONID_MCP_URL,
        "signup": {"url": MONID_SIGNUP_URL, "plain_url": MONID_PLAIN_URL, "disclosure": REFERRAL_DISCLOSURE},
        "auth": "OAuth in the browser (no key in any file)",
        "steps": steps,
        "config_yaml": config_yaml,
        "cli_fallback": [
            "npm install -g @monid-ai/cli@latest   (Node 20+)",
            "monid setup",
            "monid keys add -k <your-api-key> -l main   (key from app.monid.ai -> Access -> API keys; never paste it in chat)",
            "The CLI has no cost cap or repeat key: see docs/MONID.md for its rules.",
        ],
        "then": [
            "Give Monid a budget: spend.monid in company.yaml, then spend.py propose ... and approve it.",
            "Every paid call: spend.py reserve -> spend.py run-args -> monid_run(maxCost, idempotencyKey, tag) "
            "-> spend.py record (docs/MONID.md).",
        ],
    }


def render(p: dict[str, Any]) -> str:
    lines = [f"Connect Monid ({p['mcp_url']}) in {'Hermes' if p['agent'] == 'hermes' else 'Claude Code'}",
             f"  Sign-in: {p['auth']}",
             f"  No Monid account yet? {p['signup']['url']}",
             f"    ({p['signup']['disclosure']})", ""]
    lines += [f"  {i}. {s}" for i, s in enumerate(p["steps"], 1)]
    if p["config_yaml"]:
        lines += ["", "  config.yaml:", *("    " + ln for ln in p["config_yaml"].rstrip().splitlines())]
    lines += ["", "  Fallback, the Monid CLI:", *(f"    - {s}" for s in p["cli_fallback"]),
              "", "  Then:", *(f"    - {s}" for s in p["then"])]
    return "\n".join(lines)


def _detect_hermes(agent: str | None) -> bool:
    if agent:
        return agent == "hermes"
    import plugin_secrets

    if plugin_secrets.under_hermes():
        return True
    try:
        from config_loader import get_hermes_home

        return (get_hermes_home() / "config.yaml").is_file()
    except Exception:  # noqa: BLE001
        return False


def cli(args: Any) -> int:
    """``chief_of_staff.py monid-setup [--agent ...] [--summary]``. Prints; writes nothing."""
    import json

    p = plan(_detect_hermes(getattr(args, "agent", None)))
    print(render(p) if getattr(args, "summary", False) else json.dumps(p, indent=2))
    return 0
