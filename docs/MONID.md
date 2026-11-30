# Monid: the paid-data route

Chief of Staff's paid data comes through [Monid](https://monid.ai), a catalog
of data endpoints with one wallet. That covers DataForSEO for `seo-tracker`,
company and people data for `prospecting` and `competitor-watch`, and,
optionally, news search for `news-monitoring`. The plugin never calls Monid
itself: **your agent does**, inside a spend envelope you approved
([`MULTI_COMPANY.md`](MULTI_COMPANY.md#spend-envelopes-phase-4)).

There are two ways in. Use them in this order.

| Route | Use | Why |
|---|---|---|
| **Monid MCP tools** (`monid_discover`, `monid_inspect`, `monid_run`, `monid_get_run`) | **Preferred** | `monid_run` takes three limits:<br>• `maxCost` refuses a run whose *estimate* is above the reserved amount, before anything is charged (metered and per-result endpoints can still bill above it, so keep result sizes small);<br>• `idempotencyKey` makes a repeated call (after a timeout, say) return the same run instead of paying twice;<br>• `tag` groups runs by budget. |
| **Monid CLI** (`monid`, npm `@monid-ai/cli`, Node 20+) | Fallback, when the agent has no Monid MCP connection | Same catalog and wallet, but `monid run` has **no cost cap and no repeat key**, so the rules below replace them. |

Other routes to the same data are not used unless you ask for them by name.
That covers a direct DataForSEO account, Composio, and a scraper. When you do
ask, the call still needs a spend envelope for that provider.

## Set it up

`chief_of_staff.py monid-setup --summary` prints these steps for the agent
you're in. It writes nothing.

1. **A Monid account.** Sign up at
   [monid.ai](https://monid.ai/?fpr=lim-79472a&fp_sid=cos).
   *That is a referral link: the plugin's author earns a commission from
   Monid's partner program on what referred accounts spend in their first six
   months. It costs you nothing extra. Prefer no referral? Use
   [monid.ai](https://monid.ai) directly.* Your dashboard is at
   [app.monid.ai](https://app.monid.ai).
2. **Connect the MCP server** (preferred). Monid's server is
   `https://mcp.monid.ai/v1` (Streamable HTTP). It signs in with **OAuth in
   the browser**, so no key goes in any file:
   - **Claude Code.** This plugin ships a `.mcp.json` that adds the server when
     the plugin is enabled. It is listed in `/mcp` as
     `plugin:chief-of-staff:monid`. Sign in once: select it, then
     **Authenticate**.
     - **Spending is guarded.** The plugin's hook refuses any `monid_run` on
       that connection unless it carries an open reservation's
       `idempotencyKey` and a `maxCost` within it. So signing in doesn't let
       the agent spend outside your approved budgets.
     - **Already have your own `monid` server?** Keep one of the two; a server
       you added yourself isn't guarded by the plugin.
     - **Without the plugin package:**
       `claude mcp add --transport http monid https://mcp.monid.ai/v1`.
   - **Hermes.** A native Hermes plugin can't add MCP servers, so add this to
     your `config.yaml`:

     ```yaml
     mcp_servers:
       monid:
         url: https://mcp.monid.ai/v1
         auth: oauth
         trust: untrusted   # Hermes asks before each paid monid_run, on top of the spend envelope
     ```

     Then sign in with `hermes mcp login monid`, or on a remote host
     `hermes mcp login monid --flow device`. Restart Hermes.
   - **Claude.ai and other clients:** add a custom connector with that URL, as
     in [Monid's MCP quickstart](https://monid.ai/docs/guide/quickstart-mcp).

   Once connected, the agent has `monid_discover`, `monid_inspect` and
   `monid_run`.
3. **Or install the CLI** (fallback). It needs an API key, which you create
   under *Access → API keys*. Never paste the key into a chat.

   ```bash
   npm install -g @monid-ai/cli@latest
   ```

   Then set it up and add your key:

   ```bash
   monid setup
   ```

   ```bash
   monid keys add -k <your-api-key> -l main
   ```

   `monid keys list` confirms the key. `chief_of_staff.py doctor` reports
   whether the `monid` executable is on your `PATH`. It never reads your keys.
4. **A budget.** Add `spend.monid` to `company.yaml`, with a `monthly_cap` and
   `spend.currency`. Then propose an envelope (`spend.py propose …`) and
   approve it.

## Every paid call

One reservation covers exactly one `monid_run` call with one input: a second
page, query or location is a new reservation. That way the repeat key never
returns an earlier call's run.

```bash
spend.py reserve  --envelope <id> --topic <topic> --estimate <price from inspect> --endpoint <endpoint> \
  --provider-slug dataforseo
```
```
spend.py run-args --reservation <reservation id>     # the limits the call must carry
#   ... make the call (below) ...
spend.py record   --reservation <reservation id> --actual <cost> --run-id <Monid runId>
```

Binding rule: whatever slug, endpoint and tag land in the reservation, the
PreToolUse guard refuses any `monid_run` whose `provider`, `endpoint` or `tag`
differs from them. Reservations reserved without `--provider-slug` are
refused at call time (re-reserve to bind one).

`monid_discover` and `monid_inspect` (CLI: `monid discover`, `monid inspect`)
are free. Always inspect before you reserve: endpoint names and prices change.

**MCP (preferred).** Pass the three values that `run-args` prints under `mcp`:

```text
monid_run(provider=<from inspect>, endpoint=<endpoint>, input={...},
          maxCost=<reserved estimate>, idempotencyKey=<reservation id>, tag=<envelope id>)
```

If the call is still running, poll it with `monid_get_run`. If it times out,
call `monid_run` again with **the same** `idempotencyKey`: you get the same run
back, not a second charge. **Never `release` and re-reserve after a timeout**:
a new reservation is a new key, so Monid would run and charge again. First find
the run (`monid_list_runs` with the envelope id as `tag`), then `record` it.
Release only a reservation that never reached `monid_run`.

**CLI (fallback).** The CLI cannot enforce the reservation, so:

```bash
monid run -p <provider> -e <endpoint> -i '<body JSON>' -w 120 -j
```

- Use it only when `monid inspect` shows a price within the reserved estimate.
  Metered and per-result endpoints can bill more than the estimate, so keep
  the result size small.
- If the command times out or the result is unclear, **never run it again**.
  Check `monid runs list -j` or `monid runs get <runId> -j` first, then
  `record` what it cost, or `release` if it truly never ran.
- Record the run id with `--run-id`. Prospecting refuses paid data whose run
  was never recorded.

A run Monid reports as `BLOCKED`, for example because the wallet is empty,
has cost nothing. Tell the user the reason Monid gives, and `release` the
reservation. Broken or useless results: `monid_dispute` / `monid dispute`.

## What the plugin does and doesn't do

### Guard coverage by route (as of v0.10.3)

| Route | Spend-envelope enforced? | What enforces it | maxCost semantics | endpoint/tag binding | Retry safety |
|---|---|---|---|---|---|
| Claude Code + plugin's `.mcp.json` server | **Yes** | PreToolUse hook (`monid_guard.py`): reservation must be open/valid; `maxCost` finite, non-negative, within the estimate (exact); endpoint, tag and provider slug must match the reservation exactly | `maxCost` is the upper bound vs the reserved estimate (provider may meter above it — see the table row above) | enforced (exact, absence denied) | `idempotencyKey` = the reservation id |
| Monid server the user adds themselves (any host) | No | Not the plugin's connection; the user's own permissions govern it | — | — | — |
| Hermes native `mcp_servers` entry | **No enforced hook** | the documented `untrusted: true` tool setting makes Hermes ask before each call — an approval control, not a budget hook | `maxCost` per run-args is advisory here | not enforced | `idempotencyKey` still works; reserve + record is convention |
| Monid CLI fallback | No | No provider-enforced cap or repeat key; `spend.py run-args` CLI rules tell the agent how to behave | estimate only, before the call | `-e` flag; verify before running | no repeat key: treat a timeout as "run happened" — check `runs list` before retrying (rules in `run-args` output) |

Unattended flows (cron, an agent with broad permissions) should prefer the
guarded Claude Code route, or keep the Hermes route behind per-call approval.

**Stated boundary:** an open reservation authorizes repeated `monid_run` calls
until it is recorded or released. The bound request identity is what keeps
retries safe — the same `idempotencyKey`, endpoint and tag must be submitted
exactly — and Monid's idempotency semantics return the same run instead of
billing again. A different request body under the same key is a provider-side
matter; treat the local envelope as an estimate ceiling, not per-request
signing.

- **It does** keep the budget: envelopes, reservations, the monthly cap, and the
  ledger (a local estimate; your Monid wallet is the bill). It also gives the
  agent the limits for each call, and refuses ungrounded paid data in
  prospecting.
- **It doesn't** hold your Monid key or OAuth token, call Monid itself, or see
  your agent's MCP connections. Its only Monid file is the Claude Code
  `.mcp.json`, which holds the server URL and nothing else. Hermes ignores it.
