---
name: daily-briefing
description: "Use when producing the Chief-of-Staff daily command-center briefing from Gmail, Calendar, deadlines, pipeline, to-dos, and bookkeeping sources."
version: 0.1.0
author: "moonlight-lupin"
license: Apache-2.0
metadata:
  hermes:
    tags: [chief-of-staff, briefing, gmail, calendar, deadlines, finance]
    related_skills: [google-workspace, deadline-tracker, pipeline-manager, todo-list, bookkeeper, calendar-manager]
---

# Daily Briefing

## Overview

Daily Briefing is the Chief-of-Staff plugin's daily command center. It consolidates the minimum set of signals the operator needs to act today: urgent email, today's and tomorrow's calendar, statutory/commercial deadlines, stale pipeline, overdue/open to-dos, and accounts receivable/payable risk.

Read-only. Every mutation routes to its source skill with explicit user confirmation.

**Write scope, precisely:**

- **Always read-only:** Gmail, Calendar, the source YAML files (pipeline,
  deadlines, jurisdiction packs), and every other data source the briefing
  reads. Never modify, move, or delete them.
- **Permitted writes (and only these):** the archive-merge section envelope at
  `<project_root>/.cos-tmp/briefing-sections.json` (the archive-merge step
  creates and deletes it), and the generated section merged into the local
  briefing archive (`paths.project_root`/`briefing.md`) through
  `briefing_attribution.py merge`. Operator-configured source exclusions and
  per-source failures must still be reflected in the final health status.

A cron run that refreshed its local archive earlier the same day must not
present cached content as a fresh source sweep: say when the data was
collected, or collect live.

## When to Use

Use this skill when the user asks:

- "Briefing"
- "What's happening today?"
- "What needs my attention?"
- "Daily briefing"
- "Anything urgent?"

Also use it for the scheduled daily cron job at `delivery.briefing_time` from `company.yaml`.

Also use when the operator addresses their Chief of Staff by its configured name (`assistant.name` in company.yaml), e.g. "Ask <name> to check my email" / "<name>, what's on today?".

Do **not** use this skill for deep analysis of one source. If the user asks only for deadlines, pipeline, invoices, calendar, or tasks, load the dedicated source skill instead.

## Trends

Trend snapshots accrue when `skills/daily-briefing/scripts/daily_briefing.py run` or `notify` runs (not `--dry-run`). The `chief_of_staff.py daily` command and the agent-composed cron briefing do not write snapshots. To build history, invoke the `daily_briefing.py` entry point on a schedule. Snapshots live in the `briefing_trends` KV store and render as a Trends section on the HTML briefing.

## Required Sources

Daily Briefing pulls from exactly these six source families:

| Source | What to read | How |
|---|---|---|
| Mail inbox | Unread priority threads, unread client threads, signature requests, invoice notices | Fetch via an approved workspace access path (see **Workspace Access**); normalize to the `message` shape in `shared/scripts/schemas.py`. Gmail query templates live in `shared/config/queries.yaml` |
| Calendar | Today + tomorrow events, especially meeting join links | Fetch today + tomorrow events via an approved workspace access path; normalize to the `event` shape in `shared/scripts/schemas.py` |
| Deadline Tracker | Overdue, due ≤7 days, due ≤30 days | Read `company.yaml` + jurisdiction pack; use `deadline-tracker`/`date_utils.py` logic |
| Pipeline Manager | Stale deals and recent stage/activity movement | Read `{project_root}/pipeline.yaml` |
| To-Do List | Open items, overdue items, high-priority items | Read `{project_root}/todos.yaml` |
| Bookkeeper | Overdue invoices and outstanding AR total | Read `{project_root}/invoices.yaml` |

Configuration comes from `shared/config/company.yaml`:

```yaml
google:
  account: default                 # optional google-workspace account profile
  service_account_path: ~/.hermes/secrets/acme-google-service-account.json
  delegate_email: founder@example.com
paths:
  project_root: ~/.hermes/projects/acme/
delivery:
  briefing_time: "20:00"
  channel: telegram
  timezone: Asia/Singapore
  use_client_codes: false
```

If `shared/config/company.yaml` is missing, stop and tell the user to copy `shared/config/company.yaml.example` to `shared/config/company.yaml` and complete onboarding. Do not guess company data.

## Workspace Access

Daily Briefing needs **unread priority mail** and **today + tomorrow calendar events with join links**. Obtain workspace data through an approved workspace access path — see `shared/docs/workspace-access.md`. Normalize to canonical shapes in `shared/scripts/schemas.py`.

### Mail Query Rules

1. Load templates from `shared/config/queries.yaml` first. If absent, fall back to `shared/config/queries.yaml.example` and state that defaults are being used.
2. Use only pre-built templates; do not invent broad mailbox searches for scheduled briefings.
3. Substitute placeholders such as `{client_name}`, `{contact_email}`, `{domain}`, `{invoice_id}`, and `{days}` from pipeline/invoice/company records.
4. For generic unread priority, use `briefing_unread_priority` as-is.
5. For client-specific unread checks, iterate active deals in `pipeline.yaml` and apply `briefing_unread_clients` per deal/contact.
6. For signature and invoice flags, use `documents_for_signature`, `invoices_received`, and `invoices_sent_followup` when present.

Return enough metadata for the briefing: thread/message ID, sender, subject, date, snippet, tags/labels, and whether attachments exist. Do not fetch message bodies unless snippets are insufficient to determine urgency.

### Calendar Query Rules

List events from local midnight today through tomorrow 23:59:59 in `delivery.timezone` (pass those bounds as the `start`/`end` window to whichever access path is used).

Normalize each event into: local start/end, title, attendees, organizer, location, conference/join link, and event ID. Include meeting join links prominently. Skip declined events and low-signal all-day holds unless they affect availability.

## Notion Input (optional)

If a Notion connector is available, add a `notion` block to the `--input`
envelope:

- `pages`: pages edited in the last 24 hours (`id`, `title`,
  `last_edited_time`, `last_edited_by`, `url`). Set `mentions_operator: true`
  on pages that @-mention the operator.
- `comments`: comments from the last 24 hours (`id`, `page_id`,
  `page_title`, `author`, `created_time`, `mentions_operator`).
- `databases`: the rows of each database mapped under `notion.databases`
  (`pipeline`, `todos`), in the same shape `notion-sync` reads.

The briefing then adds a **Notion** section. It shows mentions and
Notion-only tasks that are due or overdue under Needs Attention, sync
conflicts, and a suggested `notion-sync` run when Notion edits are waiting for
review. Summarising is read-only: it queues nothing.

Leave the block out entirely when Notion is not connected; the output is then
unchanged. Record shapes are in `shared/scripts/schemas.py` (`notion_page`,
`notion_comment`, `notion_row`). `text` fields are used only for matching and
are never rendered. Never paste page or comment text into chat or the output.

## Aggregation Workflow

1. **Load central config.** Use `shared/scripts/config_loader.py` if available, otherwise read `shared/config/company.yaml` directly. Completion criterion: `company`, `google`, `paths.project_root`, and `delivery` are known.
2. **Resolve dates.** Get the current date in `delivery.timezone`. Use ISO dates internally and human-readable dates in the heading. Completion criterion: today/tomorrow windows are timezone-explicit.
3. **Load local YAML sources.** Read `{project_root}/pipeline.yaml`, `{project_root}/todos.yaml`, `{project_root}/invoices.yaml`, and optionally `{project_root}/expenses.yaml` if finance context requires it. Missing files count as empty lists after stating the file is not initialized.
4. **Run Gmail templates.** Execute `briefing_unread_priority`, client-specific `briefing_unread_clients`, and relevant document/invoice templates. Completion criterion: unread count and key threads are deduplicated by thread/message ID. **Reply awareness:** after collecting inbox/unread hits, suppress any message whose thread already contains a later message from the operator (`in:sent` lookback). Do not list a thread as outstanding if the operator has already replied.
5. **Run Calendar query.** Fetch today + tomorrow events and extract Meet links. Completion criterion: every meeting with a conference link shows a clickable join URL.
6. **Compute deadlines.** Use `deadline-tracker` rules: statutory pack + custom deadlines, categorized as overdue, within 7 days, within 30 days. Completion criterion: no due-within-30 item is omitted.
7. **Detect pipeline attention.** Flag stale non-terminal deals using `stale_threshold_days` and summarize recent movements from `notes`, `stage_history`, `last_activity`, or document timestamps where available. Completion criterion: stale deal count and most important stale items are shown.
8. **Detect finance attention.** In `invoices.yaml`, calculate overdue AR (`direction: sent` not paid and due before today), outstanding AR total (sent/unpaid), and any AP due/overdue if present. Completion criterion: totals preserve currency and invoice IDs.
9. **Detect task attention.** In `todos.yaml`, show overdue, due today, and open high-priority tasks first. Completion criterion: open items are sorted by priority then due date.
10. **Rank urgent items.** Build `Urgent / Action Needed` from same-day response needs, overdue deadlines, overdue invoices/AP, overdue to-dos, meetings needing preparation, signature requests, and stale deals that require follow-up. Completion criterion: every urgent item links back to its source.
11. **Render sections.** Use the required output format and skip empty sections. If nothing is urgent, lead with exactly: `No urgent items.`

## Urgency Classification

An item belongs in `🔴 Urgent / Action Needed` if any of these are true:

- Gmail template marks it as urgent/action required/approval/deadline and it is unread.
- Calendar has a meeting today that lacks obvious prep or has client/pipeline context.
- Deadline is overdue or due within 7 days.
- Invoice is overdue or payment is due today.
- To-do is overdue, due today, or `priority: high` with no later due date.
- Deal is stale and in an active commercial stage such as `Proposal Sent`, `Contract Sent`, `NDA Signed`, or `Contract Signed`.
- Email asks for signature or review of a document.

Do not inflate urgency. If a source has only FYI items, keep them in its section, not in urgent.

## Output Format

Use this exact shape, omitting sections that have no content:

```text
📋 Daily Briefing — {date}

🔴 Urgent / Action Needed
{items requiring response today}

📅 Calendar (Today + Tomorrow)
{events with Google Meet links}

⏰ Deadlines
🔴 Overdue / 🟡 ≤7 days / 🟠 ≤30 days

📊 Pipeline
{stale deals, recent stage movements}

💰 Finance
{overdue invoices, outstanding AR total}

✅ To-Dos
{open items sorted by priority}

📧 Inbox Summary
{unread count, key threads}

🟢 All Clear
{or: note what's handled}
```

Formatting rules:

- If nothing is urgent, place `No urgent items.` immediately after the heading before other sections.
- Skip empty sections completely; do not print headings with `None` or `No items` unless the absence itself is useful.
- Keep each bullet short: action, source, due/date, owner/contact, link/ID if available.
- Use client codes instead of full client names when `delivery.use_client_codes: true` or the delivery channel may be observed.
- Do not expose full email bodies, private invoice details, or sensitive contract terms in notification channels. Include IDs and short summaries.

## Archive Merge (Generated-Section Attribution)

The briefing archive (`project_root/briefing.md`) preserves operator annotations across daily runs. The composed Telegram briefing itself is never marked; plain-text delivery stays unmarked.

After composing the Output Format message, write section bodies to `project_root/.cos-tmp/briefing-sections.json`:

```json
{"version": 1, "sections": {"<registry-id>": "<markdown body>"}}
```

Registry ids: `urgent`, `calendar`, `deadlines`, `pipeline`, `finance`, `todos`, `inbox-summary`, `all-clear`, `pending-high`, `pending-medium`, `pending-low`. Omit sections with no content (omitted = not emitted = known-but-empty). `header` and `footer` are CLI-only; never include them.

Write the envelope from the plugin root:

```bash
.venv/bin/python - <<'PY'
import json, os
from pathlib import Path
root = Path("<project_root>")
os.makedirs(root / ".cos-tmp", exist_ok=True)
envelope = {"version": 1, "sections": {"<registry-id>": "<markdown body>"}}
(root / ".cos-tmp" / "briefing-sections.json").write_text(
    json.dumps(envelope),
    encoding="utf-8",
)
PY
```

Then invoke the helper from the plugin root:

```bash
.venv/bin/python shared/scripts/briefing_attribution.py merge --artifact briefing --sections <project_root>/.cos-tmp/briefing-sections.json
```

Never merge manually, and never edit `briefing.md` markers. Check stdout JSON `status`: `merged` or `noop` is success. `refused` or `error` means report `reason` to the operator and do not retry with modified content. The helper deletes the envelope on every exit except lock-busy (exit 4) and crash. On exit 4, report to the operator and leave the envelope in place; one unchanged retry after waiting is acceptable, and never retry with modified content. Verify `status` and pass `reason` through on refusal.

## Section Guidance

### 🔴 Urgent / Action Needed

Use bullets such as:

```text
• Reply today: {sender/client_code} — {subject} ({thread_id})
• Deadline overdue: {requirement} was due {date} ({authority})
• Invoice overdue: {invoice_id} — {currency} {amount} due {date}
• Meeting prep: {time} {title} — {meet_link}
```

### 📅 Calendar

Group by `Today` and `Tomorrow`. Include Meet links:

```text
Today
• 10:00–10:30 — Acme sync — [Meet]({url}) — attendees: John, Alicia
Tomorrow
• 14:00–15:00 — Proposal review — [Meet]({url})
```

### ⏰ Deadlines

Show categories only when non-empty:

```text
🔴 Overdue
• {date} ({days}d): {name} — {authority}; {next action}
🟡 ≤7 days
• ...
🟠 ≤30 days
• ...
```

### 📊 Pipeline

Prioritize stale active deals and recent stage movement:

```text
• Stale: {deal_id}/{client_code} in {stage} for {days_inactive}d — suggested follow-up: {action}
• Moved: {deal_id}/{client_code} {from_stage} → {to_stage} on {date}
```

### 💰 Finance

Preserve currencies; do not sum across currencies without grouping:

```text
• Overdue AR: {invoice_id} {currency} {amount} from {client_code}, {days_late}d late
• Outstanding AR: SGD 12,500 across 3 unpaid invoices
```

### ✅ To-Dos

Sort by `priority` (`high`, `medium`, `low`) then due date. Include source/tag:

```text
• HIGH due today — {title} ({id}, tags: sales/acme)
```

### 📧 Inbox Summary

Report total unread retrieved and key threads:

```text
Unread priority threads: 5. Client unread threads: 3.
• {sender/client_code}: {subject} — {why it matters}
```

### 🟢 All Clear

Use only when there is no urgent/action-needed content. State what was checked:

```text
🟢 All Clear
Checked Gmail priority queries, calendar, deadlines, pipeline, invoices, and to-dos. No same-day action items found.
```

## Cron Setup

Daily Briefing is normally installed as a Hermes cron job using `delivery.briefing_time`, `delivery.channel`, and `delivery.timezone` from `company.yaml`.

### 1. Read Config

```bash
.venv/bin/python - <<'PY'
import yaml, sys
sys.path.insert(0, "./shared/scripts")
from config_loader import load_config
# Resolves the ACTIVE company configuration: CHIEF_OF_STAFF_CONFIG override,
# the registry-selected company, or this plugin's shared/config/company.yaml.
cfg = load_config(None, quiet=True)
if cfg is None:
    raise SystemExit("no company.yaml resolved — check CHIEF_OF_STAFF_CONFIG / the registry")
print(cfg["delivery"]["briefing_time"], cfg["delivery"]["timezone"], cfg["delivery"]["channel"])
PY
```

### 2. Convert to Cron Schedule

For a daily briefing at `HH:MM`, use:

```text
{minute} {hour} * * *
```

Example for `20:00`:

```text
0 20 * * *
```

### 3. Create the Cron Job

Use the Hermes cron CLI. If your installed CLI flags differ, run `hermes cron create --help` and preserve the schedule, skills, delivery channel, workdir, and prompt file. Substitute `<plugin-root>` with this install's resolved plugin root and run the two commands from it.

```bash
cat > "$TMPDIR/chief-of-staff-daily-briefing.prompt" <<'PROMPT'
You are running the scheduled Chief of Staff Daily Briefing.

This cron run is self-contained. Do not rely on conversation history.

Plugin root: <plugin-root> (resolve from the installed plugin; do not assume /root or any home)
Config file: the ACTIVE company.yaml — resolved by `config_loader.load_config(None)`
  (honours the CHIEF_OF_STAFF_CONFIG override and the company registry before
  falling back to <plugin-root>/shared/config/company.yaml; multi-company
  installs must NOT assume the default path)
Query templates: next to that config file (shared/config/queries.yaml)
Jurisdiction packs: <active config dir>/jurisdictions/ (list the directory; pick the pack whose
  file name matches the configured ssic/jurisdiction — never guess a file name)
Required skill: chief-of-staff:daily-briefing

Task:
1. Load the chief-of-staff daily-briefing skill.
2. Read company.yaml for delivery.briefing_time, delivery.channel, delivery.timezone, google account/delegate, and paths.project_root.
3. Pull unread priority/client/signature/invoice mail signals through an approved workspace access path, using queries.yaml templates only.
4. Pull calendar events for today and tomorrow with join links through an approved workspace access path.
5. Read deadlines from company.yaml plus the jurisdiction pack and categorize overdue, ≤7 days, and ≤30 days.
6. Read pipeline.yaml, todos.yaml, and invoices.yaml from paths.project_root.
7. Produce the Daily Briefing in the required format, skipping empty sections.
8. If nothing is urgent, lead with exactly: "No urgent items."
9. Protect confidentiality; use client codes when delivery.use_client_codes is true.
10. Do not modify email, calendar, YAML files, Drive, cron jobs, or any source data.

Deliver the final briefing to the configured delivery.channel.
PROMPT

hermes cron create "0 20 * * *" \
  --title "chief-of-staff:daily-briefing" \
  --skills "chief-of-staff:daily-briefing,google-workspace" \
  --delivery "telegram" \
  --workdir "<plugin-root>" \
  --prompt-file "$TMPDIR/chief-of-staff-daily-briefing.prompt"
```

Replace `0 20 * * *` and `--delivery telegram` with the values from `company.yaml`.

## Confidentiality Rules

- Use client codes or deal IDs where public delivery channels may be visible.
- Never paste full email bodies, contract clauses, or bank/payment details into scheduled notifications.
- Include enough source identifiers for follow-up: email thread ID, event ID, deal ID, to-do ID, invoice ID.
- Keep scheduled output concise. The briefing is a command center, not a data dump.

## Common Pitfalls

1. **Mutating sources during briefing.** Do not mark emails read, create to-dos, move deals, or update invoices from this skill.
2. **Inventing Gmail queries.** Scheduled runs must use `queries.yaml` templates so behavior is predictable and auditable.
3. **Losing timezone.** Calendar windows and due-date wording must use `delivery.timezone`.
4. **Double-counting email threads.** Deduplicate by thread/message ID across generic and client-specific searches.
5. **Summing mixed currencies.** Group finance totals by currency.
6. **Printing empty headings.** Skip empty sections; only include `All Clear` when genuinely clear.
7. **Overexposing private details.** Notifications should be actionable but not a data leak.
8. **Credential paths are install-specific.** Service-account keys live where
   `company.yaml` (`google.service_account_path`) or the `GOOGLE_SERVICE_ACCOUNT_JSON`
   secret says — never a prompt's literal text. When a provider run reports "Not
   authenticated", resolve the key from the active config and pass the account
   flags that install requires, or read the failure rather than guessing.
   Provider runs via `workspace_client.get_workspace_client` inject these
   themselves; set flags only for direct `google_api.py` calls.
9. **Cron prompt paths may not match the install.** Any path in a prompt or
   skill is a reference example: resolve every path against the active config
   (`config_loader.get_config_dir()`, `paths.project_root`) and the actual
   filesystem before reading or writing. Never act on a path literal copied
   from older documentation.
10. **`execute_code` is blocked in cron mode** (no user to approve). For
   scheduled runs, write a small read-only runner to `TMPDIR` that imports
   `workspace_client.get_workspace_client`, executes the `queries.yaml`
   templates plus the calendar window, dumps JSON, and run it with a
   background terminal, then collect it.

## Verification Checklist

- [ ] `company.yaml` was loaded and `project_root`, `delivery`, and `google` settings resolved.
- [ ] Mail searches used an approved workspace access path (connector tools, workspace_client, or --input) and `queries.yaml` templates.
- [ ] Calendar query covered today + tomorrow in the configured timezone and included join links.
- [ ] Deadlines were categorized into overdue, ≤7 days, and ≤30 days.
- [ ] `pipeline.yaml`, `todos.yaml`, and `invoices.yaml` were read from `project_root`.
- [ ] Urgent items are source-linked and not exaggerated.
- [ ] Empty sections were skipped.
- [ ] If no urgent items exist, the briefing leads with `No urgent items.`
- [ ] No source data was modified.
