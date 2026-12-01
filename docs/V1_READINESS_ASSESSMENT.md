# v1.0 readiness: go/no-go

Assessed 2026-11-12, after the eight readiness PRs (#40–#45, #49, #50). Updated
2026-11-27 for 0.9.1, and again on 2026-12-01 for 0.10.5. 1.0 waits on the owner
steps below.

## Verdict

**Not yet: conditional GO.** No known code blocker remains at 0.10.5. Of the four
owner steps, Hermes's validator is done: it passed with a `safe` scan at 0.10.5 on
2026-12-01. Three remain: record the live evidence (now including `google_mcp`),
turn on repository protections, and publish the advisory. Tag 1.0 once those three
are done.

## What changed since 0.9.0

| Area | Before | Now | PR |
|---|---|---|---|
| Approvals | An agent could approve through plugin commands or environment flags | Decisions are signed in the Hermes gateway; each execution needs a single-use grant bound to its target | #40 |
| Accounts | An action could run from whichever account the client used | The action is bound to its account and identity, and drift is refused before the write | #41 |
| Untrusted content | Payload paths, wiki text and workflow strings were trusted | Paths are confined, re-injected text is fenced, workflows can't self-approve, and secrets are redacted | #42 |
| Live verification | "Execution-verified" lived in code comments | An evidence matrix; a `live` label needs a dated record; failed sends are never retried silently | #43 |
| Spend | Overruns were silent; currencies could mix; provenance was unchecked | Overruns are surfaced, one currency per provider, stale reservations are recoverable, paid data needs a recorded run | #44 |
| Supply chain | Unpinned actions; unbounded `requirements.txt`; vulnerable floors | SHA pins, read-only tokens, pip-audit on the newest and the minimum versions, Dependabot, CODEOWNERS | #45 |
| Maintainability | Three copies of the execution path | One `run_approved`; pre-call refusals are never final | #49 |
| Demo and docs | A briefing-only demo; a README example that failed | The seven-step `demo --flow`; onboarding tested; catalog rules 1–19 checked | PR 8 |

## What changed since 0.9.1

| Area | Now | PR |
|---|---|---|
| Google Workspace MCP | New `google_mcp` provider over Google's official MCP servers; Google's own confirmation prompt is answered only by the user; wire contract checked against the live servers | #52, #55 |
| Paid data | Monid is the preferred route (MCP first, CLI fallback); a fail-closed hook refuses any `monid_run` outside an open reservation, with a strict `maxCost` and the endpoint, tag and provider bound to it | #53, #56, #59 |
| Tests | Each run gets a private temp directory; path probes are unique | #58 |
| CI | `checkout` 7.0.1, `setup-python` 7.1.0, `upload-artifact` 7.0.2, still SHA-pinned | #46–#48 |

Tests at 0.10.5: 4139 passed, 1 skipped. At 0.9.1: 3760. Every PR had an independent adversarial review, and
each finding was fixed with a regression test or written down as an accepted risk
below.

## Blockers: owner actions before tagging 1.0

1. ~~**Run Hermes's validator at the release commit.**~~ **Done, 2026-12-01 at 0.10.5.**
   Validation passed and the scan verdict is `safe` (Hermes v0.23.1). At 0.10.5 a
   `curl`-into-`bash` install line in `docs/google-mcp-live-connection.md` had turned
   the scan to `caution`; it now downloads, then runs, and a test keeps such lines
   out. The two `os.environ` snippets behind the 0.9.0 `caution` were rewritten. Paste the
   report into the catalog PR, and run it again for each release
   (`docs/HERMES_CATALOG.md`).
2. **Refresh the live evidence** for every provider you advertise:
   `connect_workspace.py --verify-writes --record-evidence`, then promote the candidates
   in a reviewed change. As of 2026-12-01 the matrix has `google_api` 5 `live`,
   `composio` 11, `composio_microsoft` 19, native `m365` 0, and `google_mcp` 0 (all 20
   of its actions are `catalog`). #55 checked `google_mcp` against the live servers,
   but that run was not recorded as evidence, so it doesn't count yet.
3. **Turn on repository protections** in GitHub settings: "Require review from Code Owners",
   the required checks `test (3.11)`, `test (3.12)` and `security`, and secret scanning
   with push protection.
4. **Publish the security advisory** for the approval, account and untrusted-content fixes
   (#40–#42), as agreed ("fix in public PRs, advisory later"), before announcing 1.0.

## Accepted risks (documented, not fixed)

- **Same-user shell.** An agent that can write and run code as the same OS user can still
  forge a decision or call a provider directly. Mitigations: Hermes command approval, the
  deny rules, the enrolment audit and an isolated terminal backend. See `SECURITY_MODEL.md`.
- **Agent-native connectors.** The plugin can't see which account an agent's own
  connector acts as. `claim` names the account, and `record-execution` audits what the
  agent reports.
- **Native Microsoft Graph** is code-complete but has never run against a real tenant.
  `capabilities` reports 0 live actions for it.
- **Spend.** The ledger is a local estimate, not the invoice. Two concurrent proposals in
  different currencies are not serialised. One recorded run can back several paged ingests.
- **Monid spend.** `maxCost` caps a run's estimate, not its bill: metered and
  per-result endpoints can charge more. The CLI fallback has no cap at all, and a
  Monid server the user added themselves is outside the plugin's guard. Your Monid
  wallet is the real bill.
- **The demo** plays the gateway's part itself. It says so on screen.
- **`--verify-writes`** sets the break-glass flags in-process for its own create-and-clean-up
  probes. It is operator opt-in and is ignored on enrolled stores.

## Next (after 1.0)

- Keep the gateway signing key in the Hermes secret store, so a restart doesn't
  need re-enrolment.
- Per-company secret names for multi-company installs under Hermes.
- Retire or redesign roadmap item 4.2 (token cache): it conflicts with catalog rule 11.
- `bootstrap.py --workspace-provider agent` for hosted sessions. Drop the Google
  placeholder on m365 installs, and stop `readiness` repeating the hosted-session
  refusal five times.
