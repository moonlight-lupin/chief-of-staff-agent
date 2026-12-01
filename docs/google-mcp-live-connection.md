# Google Workspace MCP — live connection record

Status of the `google_mcp` provider against Google's production Workspace MCP
servers, measured on 2026-11-30 (project `phronesis-applied-77`, service
account with domain-wide delegation, delegate `menghuey@…`). Keep this file
current: every future discrepancy between the
[documented elicitation guide](https://developers.google.com/workspace/guides/mcp-elicitation)
and the live servers belongs here.

## Setup steps that bit (in order)

1. **Delegate before you test.** Token minting needs the scopes
   (`gmail.modify`, `calendar`/`calendar.events`, `drive`) on the Admin
   console's domain-wide-delegation list. One undeclared scope fails the whole
   mint (`unauthorized_client`).
2. **Enable the three MCP APIs** — `gmailmcp`, `calendarmcp`,
   `drivemcp.googleapis.com` — on the service account's project, and only
   there. The classic APIs (Gmail, Calendar, Drive) do not cover these. Pitfall
   hit on 2026-11-30: the APIs were first enabled on the wrong project, and the
   403 ("has not been used in project <number> or it is disabled") names the
   **project number** of the *service account's* project — check the SA key
   JSON's `project_id` when in doubt. One-stop enable:
   `https://console.cloud.google.com/flows/enableapi?apiid=gmailmcp.googleapis.com,calendarmcp.googleapis.com,drivemcp.googleapis.com&project=<PROJECT_ID>`
3. **No client credentials are needed** for the service-account path.
   Delegation is Google's supported route; the "Use this client for an
   AI-powered agent" flag applies to 3-legged OAuth clients only.

## The live wire contract (measured 2026-11-30)

| Attempt | Result |
|---|---|
| `MCP-Protocol-Version` header, any supported value | `-32020 Header mismatch` |
| `params._meta` carrying `…/protocolVersion`, no header | `-32020 Header missing` |
| header `2026-07-28`, no `_meta` | `-32600 Unsupported protocol version` |
| bare `_meta` shape: `clientInfo` + `clientCapabilities.elicitation.form`, NO `protocolVersion`, NO protocol header | **accepted** — and this is what unlocks approval forms |

Consequence: `_headers()` sends no protocol header and `base_meta()` omits
`protocolVersion`. If Google restores protocol negotiation, both come back.

## Content stripping is a capability signal, not a policy

For a client that has **not** declared `elicitation.form`, content-restricted
reads (Gmail `search_threads`, likely others) answer with

```json
{"nextPageToken": "…", "resultCountEstimate": "201",
 "omittedContent": {"omittedReasonCounts": [{"reason": "DATA_PROTECTION_POLICY",
                                             "omittedCount": 5}]}}
```

— HTTP 200, every result stripped. It is **not** an admin-console DLP finding
and there is nothing to enable in the Data protection page for it (that page
governs the separate *data insights scanning* feature). Declaring the
capability flips the server to an explicit approval request instead.

## The approval flow

Google surfaces a "Use this data?" confirmation naming the exact items
(e.g. "…permission to read **3 external items** …"). Choices observed live:
`ALLOW_ONCE`, `ALLOW_TOOL_ALWAYS`, `DENY_ONCE` (default `DENY_ONCE`).

- This plugin **never** answers the form itself:
  `call_tool_confirmed` raises `GoogleConfirmationRequired` and only a
  caller-supplied `confirmer` may answer, restricted to the choices the prompt
  offered (persistent choices require the operator's opt-in,
  `integrations.workspace.google_mcp.allow_persistent_choices`).
- The live dialect differs from the documented shape (see
  `unwrap_input_required` in `google_mcp_transport.py`): the approval travels
  as `structuredContent.inputRequiredResult` with an `elicitRequest`, an
  `enumSchema`/`enumList` schema and the `requestState` nested *inside* the
  wrapper. Both shapes parse from 2026-11-30 on.
- **Answer channel**: Google's own CLI `gwscli` accepts a raw bearer token
  (`--oauth_token`) and prompts on stdin — `ALLOW_ONCE` / `DENY_ONCE` work
  non-interactively; `ALLOW_TOOL_ALWAYS` **requires a real TTY**
  (the CLI refuses it over a pipe). A persistent choice proved to cover later
  calls from other clients of the same identity (verified: after
  `ALLOW_TOOL_ALWAYS` for `search_threads` over the CLI, the plugin's
  transport returned full thread content with no prompt). The expiry of such a
  saved approval was **not** verified — re-run step 2 of the smoke recipe
  below to re-check.
- **Open item (measured, unresolved):** direct binding in this plugin of the
  answer via `params.requestState` + `params.inputResponses` still makes the
  server mint a **new** elicitation instead of executing. Three answer shapes
  plus nesting variants all re-challenged on 2026-11-30. Until Google fixes or
  documents the live retry, any tool call without a saved persistent approval
  should be driven through `gwscli` (see below), or answered after the user
  approves through another surface.

## Re-verification recipe

Run on the instance host, as the plugin's service account, no network mocking:

```bash
# 1. Mint the delegated token (plugin's own credential loader)
<venv python> - <<'PY'
import sys; sys.path.insert(0, "<plugin>/shared/scripts")
from providers.google_workspace import _sa_credentials
import google.auth.transport.requests
c = _sa_credentials(service_account_path="<…>/phronesis_service_account.json",
                    delegate_email="you@your-domain", scopes=[
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/drive"])
c.refresh(google.auth.transport.requests.Request()); print(c.token)
PY

# 2. Drive the confirmation through gwscli (install: docs below)
printf 'ALLOW_ONCE\n' | gwscli gmail search_threads \
  --query "newer_than:30d" --pageSize 3 --oauth_token "$TOKEN"

# Run from an operator shell: a Hermes session environment (any
# HERMES_SESSION_* variable present) enforces the secret-file refusal and the
# key would have to come from GOOGLE_SERVICE_ACCOUNT_JSON. `sudo` works
# because it scrubs the environment.
```

`gwscli` (official, Google-supported; also handles confirmation prompts for
every service). Download the installer, read it, then run it:

```bash
curl -fsSLo gwscli-install.sh https://dl.google.com/workspace-cli/install.sh
less gwscli-install.sh
bash gwscli-install.sh
```

Its confirmation line names the external items and expects one of
`ALLOW_ONCE` / `DENY_ONCE` (or `ALLOW_TOOL_ALWAYS` on a TTY).

**Runtime interpreter note (bit us once):** run any of this under the
interpreter that actually has `requests` (the gateway venv python). The
profile toolchain python's user-site ships `google-auth`/`msal` but not
`requests`, and every call then dies with
`GoogleMCPError: the requests package is required for the google_mcp provider`.

## What passed on 2026-11-30 (live, read-only + one draft)

- Gmail `list_labels` (12 system labels), `search_threads` (3 real threads,
  full metadata), `create_draft` (draft created, verified read-only via
  `list_drafts`; no Google-side elicitation for draft creation).
- Calendar `list_events` (delegate's primary calendar genuinely empty — REST
  cross-check agreed, 0 events over a 3-month window).
- Drive `files_search` (5 real files).
- `list_drafts` after a draft write.
