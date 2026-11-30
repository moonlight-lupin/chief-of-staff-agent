#!/usr/bin/env python3
"""Read-only live smoke test for the google_mcp provider.

Verifies the connection to Google's Workspace MCP servers exactly as the
plugin drives it: provider resolution, SA token minting with delegation, and
one small read per server. No writes; nothing is sent.

Usage (inside the plugin checkout, the interpreter must have `requests`):

    python shared/scripts/google_mcp_smoke.py [--config path/to/company.yaml]
                                              [--delegate you@your-domain]
                                              [--sa path/to/sa.json]

Every check prints PASS/FAIL with the server's own reason on failure. Exit 0
only when all checks pass. See docs/google-mcp-live-connection.md for the full
verification protocol, the measured wire contract, and the gwscli recipe for
answering approval prompts.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = _PLUGIN_ROOT / "shared" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from workspace_client import get_workspace_client  # noqa: E402
from config_loader import load_config              # noqa: E402

CHECKS: list[tuple[str, str]] = []


def record(name: str, ok: bool, detail: str) -> bool:
    CHECKS.append((name, f"{'PASS' if ok else 'FAIL'} — {detail}"))
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=None, help="path to company.yaml (default: the loader's)")
    ap.add_argument("--delegate", default=None, help="override google.delegate_email")
    ap.add_argument("--sa", default=None, help="override google.service_account_path")
    args = ap.parse_args()

    def finish(code: int) -> int:
        for name, verdict in CHECKS:
            print(f"{name:14} {verdict}")
        return code

    try:
        config = load_config(args.config, quiet=True)
    except Exception as exc:
        config = None
        CHECKS.append(("config", f"FAIL — {exc}"))
        return finish(1)
    if config is None:
        CHECKS.append(("config", "FAIL — company.yaml missing or invalid"))
        return finish(1)
    provider = (config.get("integrations") or {}).get("workspace", {}).get("provider")
    if not record("provider", provider == "google_mcp", f"workspace provider is {provider!r}"):
        return finish(1)
    if args.delegate:
        config.setdefault("google", {})["delegate_email"] = args.delegate
    if args.sa:
        config.setdefault("google", {})["service_account_path"] = args.sa

    try:
        client = get_workspace_client(config)
    except Exception as exc:
        print(f"FAIL  client        {type(exc).__name__}: {exc}")
        return finish(1)
    record("client", True, type(client).__name__)

    # Token minting (delegation) — the failure point for missing delegation.
    token_fn = getattr(client, "_access_token", None)
    try:
        if token_fn is None:
            raise AttributeError("this provider has no token path")
        token_fn()
        record("token", True, "SA minted a delegated access token")
    except Exception as exc:
        record("token", False, str(exc)[:200])
        return finish(1)

    # One small read per server.
    try:
        tags = client.mail_list_tags()
        record("gmail.labels", bool(tags), f"{len(tags)} labels")
    except Exception as exc:
        record("gmail.labels", False, str(exc)[:200])

    try:
        start = datetime.now().strftime("%Y-%m-%d")
        end = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
        events = client.calendar_list(start, end)
        record("calendar.list", True, f"{len(events)} events in the next 30 days (0 is a pass)")
    except Exception as exc:
        record("calendar.list", False, str(exc)[:200])

    try:
        delegate = str(config.get("google", {}).get("delegate_email") or "phronesis")
        files = client.files_search(delegate.split("@")[0], max_results=3)
        record("drive.search", True, f"{len(files)} files (0 is a pass on an empty Drive)")
    except Exception as exc:
        record("drive.search", False, str(exc)[:200])

    # Content strip detection: a stripped read is not an error but says the
    # client identity has no saved approval for this tool yet.
    try:
        data = client.mail_search("newer_than:7d", max_results=1)
        record("gmail.search", True, f"{len(data)} threads with content"
                                     f"{'' if data else ' (0 rows — if an approval is pending, answer it via gwscli; see docs/google-mcp-live-connection.md)'}")
    except Exception as exc:
        record("gmail.search", False, str(exc)[:200])

    return finish(0 if all("FAIL" not in v for _, v in CHECKS) else 2)


if __name__ == "__main__":
    sys.exit(main())
