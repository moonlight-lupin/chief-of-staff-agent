#!/usr/bin/env python3
"""Shared fixtures for chief-of-staff plugin tests."""

import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SHARED_SCRIPTS = PLUGIN_ROOT / "shared" / "scripts"

# The whole suite gets a private temp directory: everything that resolves
# TMPDIR (tempfile, gettempdir, subprocess tools, multiprocessing listeners)
# lands inside a per-run tree, so concurrent runs — or a run next to a
# production process — cannot share paths. Field finding 2026-11-30: some
# tests touch temp space implicitly, which read-only shared /tmp made fail.
# The root must stay SHORT: multiprocessing binds AF_UNIX listener sockets
# under TMPDIR/pymp-*/listener-*, and the kernel caps sun_path at 108 bytes —
# a long private root made multiprocessing.Manager EOF on CI. Prefer a unique
# 0700 dir directly under /tmp; when /tmp is unwritable fall back to the
# environment's TMPDIR.
#
# An operator may pre-set TMPDIR to a private location OUTSIDE the system /tmp
# (e.g. a big disk-backed dir for local full-suite runs — operator-sandbox
# fixtures can reach several GB). If it is already private, it is respected,
# not overridden; only a missing or /tmp-resident TMPDIR gets redirected.
def _private_session_tmp() -> str:
    current = os.environ.get("TMPDIR")
    if current:
        resolved = Path(current).resolve()
        if resolved.parts[1:2] != ("tmp",):  # already private (not the system /tmp)
            try:
                probe = Path(current, ".cos-tests-probe")
                probe.write_text("x", encoding="utf-8")
                probe.unlink()
                return current
            except OSError:
                pass
    try:
        return tempfile.mkdtemp(prefix=f"cos-tests-{os.getpid()}-", dir="/tmp")
    except OSError:
        return tempfile.mkdtemp(prefix="cos-tests-")


os.environ["TMPDIR"] = os.environ["TEMP"] = os.environ["TMP"] = _private_session_tmp()
tempfile.tempdir = os.environ["TMPDIR"]


# Ensure shared scripts are importable
if str(SHARED_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SHARED_SCRIPTS))


@pytest.fixture(autouse=True)
def _no_real_skill_mutation(monkeypatch, tmp_path):
    """The test suite must NEVER write to the real skills/ tree.

    bootstrap._inject_assistant_name_into_skills renders assistant names into
    tracked SKILL.md files; tests that drive bootstrap() end-to-end would
    otherwise bake test-fixture values ("Ada", "Acme Advisory Pte Ltd") into
    the repository. Point the module at an empty per-test directory by default;
    injection-specific tests copy real SKILL.md files into it explicitly.
    """
    try:
        import bootstrap as _bootstrap_mod
    except ImportError:
        yield
        return
    if hasattr(_bootstrap_mod, "SKILLS_DIR"):
        monkeypatch.setattr(_bootstrap_mod, "SKILLS_DIR", tmp_path / "skills-sandbox")
    yield


@pytest.fixture(autouse=True)
def _not_a_hosted_session(monkeypatch):
    """Tests run as a local install unless they opt in to hosted mode.

    Inside a Claude Code cloud session CLAUDE_CODE_REMOTE_SESSION_ID is set for
    the whole process, which would silently flip every guardrail and run-store
    test into hosted mode. Tests that exercise hosted behaviour set it
    themselves with monkeypatch.setenv.
    """
    monkeypatch.delenv("CLAUDE_CODE_REMOTE_SESSION_ID", raising=False)


@pytest.fixture(autouse=True)
def _no_operator_state(monkeypatch, tmp_path_factory):
    """Tests never resolve to the operator's real project root or Hermes home.

    Code called without an explicit config (``StateDB(None)``, ``load_store``)
    falls back to CHIEF_OF_STAFF_PROJECT_ROOT, then ``load_config()`` — on a
    real install that is the operator's live state.db. Hermes paths fall back
    to ~/.hermes. Give every test what a clean CI checkout has: no ambient
    project root, no config, an empty per-test Hermes home and no Google
    credentials. Tests that need any of these set them with monkeypatch.
    """
    sandbox = tmp_path_factory.mktemp("operator-sandbox")
    monkeypatch.delenv("CHIEF_OF_STAFF_PROJECT_ROOT", raising=False)
    monkeypatch.setenv("CHIEF_OF_STAFF_CONFIG", str(sandbox / "no-company.yaml"))
    # No ambient multi-company registry or selection (docs/MULTI_COMPANY.md).
    monkeypatch.setenv("CHIEF_OF_STAFF_REGISTRY", str(sandbox / "no-companies.yaml"))
    monkeypatch.delenv("CHIEF_OF_STAFF_COMPANY", raising=False)
    monkeypatch.delenv("CHIEF_OF_STAFF_GROUP", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(sandbox / "hermes"))
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(sandbox / "hermes"))
    # The operator's Google credentials and script: with these a test could
    # reach the live account (the People API path falls back to the env SA).
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_PATH", raising=False)
    monkeypatch.delenv("GOOGLE_WORKSPACE_API", raising=False)


@pytest.fixture
def tmp_project_dir():
    """Create a temporary project directory with sample YAML data files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        today = date.today()
        stale_activity = (today - timedelta(days=30)).isoformat()
        recent_activity = (today - timedelta(days=5)).isoformat()

        # Sample pipeline.yaml
        (root / "pipeline.yaml").write_text(f"""\
deals:
  - id: deal-001
    client_name: Acme Corp
    contact_name: John Tan
    contact_email: john@acme.com
    stage: Proposal Sent
    value: 4500
    currency: SGD
    created: "2026-06-15"
    last_activity: "{stale_activity}"
    documents:
      - type: NDA
        path: 02_Clients/Acme Corp/NDA/NDA_signed.pdf
        status: signed
    notes: Follow up after board meeting
  - id: deal-002
    client_name: Beta Ltd
    contact_name: Jane Lee
    contact_email: jane@beta.com
    stage: Lead
    value: 2000
    currency: SGD
    created: "2026-07-05"
    last_activity: "{recent_activity}"
    documents: []
    notes: ""
""")

        # Sample invoices.yaml
        (root / "invoices.yaml").write_text("""\
invoices:
  - id: INV-001
    direction: sent
    counterparty: Acme Corp
    deal_id: deal-001
    amount: 4500
    currency: SGD
    issue_date: "2026-07-01"
    due_date: "2026-07-15"
    status: sent
    paid_date: null
    document_path: 04_Finance/Invoices_Sent/INV-001.pdf
    notes: ""
  - id: INV-002
    direction: sent
    counterparty: Beta Ltd
    deal_id: deal-002
    amount: 2000
    currency: SGD
    issue_date: "2026-06-01"
    due_date: "2026-06-15"
    status: paid
    paid_date: "2026-06-10"
    document_path: 04_Finance/Invoices_Sent/INV-002.pdf
    notes: ""
  - id: BILL-001
    direction: received
    counterparty: Google
    deal_id: null
    amount: 12
    currency: SGD
    issue_date: "2026-07-01"
    due_date: "2026-07-31"
    status: received
    paid_date: null
    document_path: 04_Finance/Invoices_Received/BILL-001.pdf
    notes: Monthly Google Workspace
""")

        # Sample expenses.yaml
        (root / "expenses.yaml").write_text("""\
expenses:
  - id: EXP-001
    category: software
    vendor: Google
    amount: 12
    currency: SGD
    date: "2026-07-01"
    status: paid
    document_path: 04_Finance/Receipts/EXP-001.pdf
    recurring: monthly
    notes: ""
  - id: EXP-002
    category: rent
    vendor: Office Landlord
    amount: 800
    currency: SGD
    date: "2026-07-01"
    status: paid
    document_path: 04_Finance/Receipts/EXP-002.pdf
    recurring: monthly
    notes: ""
  - id: EXP-003
    category: travel
    vendor: Singapore Airlines
    amount: 350
    currency: SGD
    date: "2026-07-05"
    status: paid
    document_path: 04_Finance/Receipts/EXP-003.pdf
    recurring: null
    notes: Client visit to KL
""")

        # Sample todos.yaml
        (root / "todos.yaml").write_text(
            "todos:\n"
            "  - id: todo-001\n"
            "    title: Follow up with John re proposal\n"
            "    priority: high\n"
            "    due: '2026-07-12'\n"
            "    status: open\n"
            "    source: briefing\n"
            "    tags: [sales, acme-corp]\n"
            "    created: '2026-07-09'\n"
            "    completed: null\n"
            "  - id: todo-002\n"
            "    title: Review contract from Beta\n"
            "    priority: medium\n"
            "    due: '2026-07-20'\n"
            "    status: open\n"
            "    source: manual\n"
            "    tags: [legal, beta-ltd]\n"
            "    created: '2026-07-08'\n"
            "    completed: null\n"
            "  - id: todo-003\n"
            "    title: Send invoice to Acme\n"
            "    priority: high\n"
            "    due: '2026-07-01'\n"
            "    status: done\n"
            "    source: meeting\n"
            "    tags: [finance, acme-corp]\n"
            "    created: '2026-06-28'\n"
            "    completed: '2026-07-01'\n"
        )

        yield root


@pytest.fixture
def sample_company_yaml():
    """Create a minimal company.yaml for testing."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
        config = Path(tmpdir) / "company.yaml"
        config.write_text("""\
company:
  name: "Test Company Pte Ltd"
  jurisdiction: SG
  incorporation_date: "2024-01-15"
  financial_year_end: "31 Dec"
  currency: SGD
  business_type: professional_services

google:
  service_account_path: "~/.hermes/test_service_account.json"
  domain: "test.com"
  delegate_email: "founder@test.com"

paths:
  project_root: "~/.hermes/projects/test/"
  wiki_path: "~/.hermes/projects/test/wiki/"
  templates: "~/.hermes/plugins/chief-of-staff/shared/templates/"

delivery:
  channel: telegram
  briefing_time: "20:00"
  weekly_review_day: friday
  weekly_review_time: "17:00"
  timezone: "Asia/Singapore"

sales_stages: [Lead, Proposal Sent, NDA Signed, Contract Signed, Invoiced, Paid]
stale_threshold_days: 14

calendar:
  reminder_minutes: 15
  auto_prep_brief: true

self_sign:
  signature_image: "shared/assets/signature.png"
  auto_date: true
  output_format: pdf
  party_aliases:
    - "Service Provider"
    - "Consultant"

backup:
  enabled: true
  schedule: "0 3 * * 0"
  retention_weekly: 4
  retention_monthly: 12
  drive_folder: "09_Backups/"
  exclude:
    - ".env"
    - "auth.json"
    - "state.db"
    - "sessions/"
    - "logs/"
""")
        yield str(config)

@pytest.fixture(autouse=True)
def _no_gateway_signer_leaks(monkeypatch):
    """Signed approvals (approval_signing): plugin registration in a test must
    not enrol any real store, and the gateway's in-memory signer must not leak
    from one test into the next. Tests that exercise enrolment opt in by
    patching hermes_surface._registry_configs themselves."""
    scripts = str(Path(__file__).resolve().parents[1] / "shared" / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import hermes_surface

    monkeypatch.setattr(hermes_surface, "_registry_configs", lambda: [])
    yield
    hermes_surface.deactivate_gateway_signer()
