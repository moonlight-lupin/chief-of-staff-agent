"""Monid as the preferred route for paid data (DataForSEO and others).

The agent calls Monid itself: through its MCP tools (preferred) or the Monid
CLI (fallback). The plugin's part is to make each paid call carry the budget
reservation it was approved under:

* ``spend.py run-args`` turns a reservation into the exact ``monid_run``
  limits: ``maxCost`` (the reserved estimate), ``idempotencyKey`` (the
  reservation id, so a repeat after a timeout returns the same run instead of
  paying twice) and ``tag`` (the envelope id, to find the runs later);
* the CLI has no cost cap or repeat key, so its argv comes with the rules
  that replace them;
* ``doctor`` reports whether the Monid CLI is installed, without reading keys.
"""
from __future__ import annotations

import json

import pytest

import doctor_base
import spend
from test_spend_envelopes import _approved, config  # noqa: F401  (fixture)

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


def _reserve(config, estimate=0.5, endpoint="/serp/google-organic"):  # noqa: F811
    env_id = _approved(config)
    return env_id, spend.reserve(config, env_id, "sg-fintech-leads", estimate, endpoint=endpoint,
                                 provider_slug="dataforseo")


# ── run-args ────────────────────────────────────────────────────────────────

def test_mcp_args_carry_cap_key_and_tag(config):  # noqa: F811
    env_id, res = _reserve(config, estimate=0.5)
    args = spend.monid_run_args(config, res["reservation_id"])
    assert args["mcp"] == {"maxCost": 0.5, "idempotencyKey": res["reservation_id"], "tag": env_id,
                           "provider": "dataforseo"}
    assert args["endpoint"] == "/serp/google-organic"


def test_cli_args_explain_what_the_cli_cannot_enforce(config):  # noqa: F811
    _, res = _reserve(config)
    cli = spend.monid_run_args(config, res["reservation_id"])["cli"]
    assert cli["argv"][:2] == ["monid", "run"] and "-j" in cli["argv"]
    rules = " ".join(cli["rules"]).lower()
    assert "no cost cap" in rules and "never run it again" in rules and "runs list" in rules


def test_only_an_open_reservation_gets_args(config):  # noqa: F811
    _, res = _reserve(config)
    spend.record(config, res["reservation_id"], actual=0.4, run_id="run-1")
    with pytest.raises(spend.SpendError, match="not open"):
        spend.monid_run_args(config, res["reservation_id"])


def test_unknown_reservation_is_refused(config):  # noqa: F811
    with pytest.raises(spend.SpendError, match="unknown"):
        spend.monid_run_args(config, "res_nope")


def test_cli_run_args(config, capsys):  # noqa: F811
    _, res = _reserve(config, estimate=0.25)
    assert spend.main(["--config", str(config.source_path), "run-args", "--reservation", res["reservation_id"]]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["mcp"]["maxCost"] == 0.25 and out["mcp"]["idempotencyKey"] == res["reservation_id"]


def test_repeat_key_is_the_reservation_so_retries_never_pay_twice(config):  # noqa: F811
    _, res = _reserve(config)
    a = spend.monid_run_args(config, res["reservation_id"])["mcp"]["idempotencyKey"]
    b = spend.monid_run_args(config, res["reservation_id"])["mcp"]["idempotencyKey"]
    assert a == b == res["reservation_id"]


# ── doctor ──────────────────────────────────────────────────────────────────

def test_doctor_reports_the_cli_when_installed(monkeypatch, tmp_path):
    monkeypatch.setattr(doctor_base.shutil, "which", lambda name: "/usr/local/bin/monid" if name == "monid" else None)
    result = doctor_base._check_monid_cli(False, {"spend": {"monid": {"monthly_cap": 10}}}, tmp_path / "c.yaml")
    assert result.status == "pass" and "monid" in result.detail and "MCP" in result.detail


def test_doctor_notes_a_missing_cli_without_failing(monkeypatch, tmp_path):
    monkeypatch.setattr(doctor_base.shutil, "which", lambda name: None)
    result = doctor_base._check_monid_cli(False, {"spend": {"monid": {"monthly_cap": 10}}}, tmp_path / "c.yaml")
    assert result.status == "pass" and "not installed" in result.detail


def test_doctor_skips_when_monid_is_not_configured(tmp_path):
    result = doctor_base._check_monid_cli(False, {}, tmp_path / "c.yaml")
    assert result.status == "pass" and "not configured" in result.detail


def test_doctor_never_reads_monid_keys(monkeypatch, tmp_path):
    opened = []
    real_open = open
    monkeypatch.setattr("builtins.open", lambda p, *a, **k: opened.append(str(p)) or real_open(p, *a, **k))
    monkeypatch.setattr(doctor_base.shutil, "which", lambda name: "/usr/local/bin/monid")
    doctor_base._check_monid_cli(False, {"spend": {"monid": {}}}, tmp_path / "c.yaml")
    assert not [p for p in opened if "monid" in p.lower()]


# ── skills and docs point at the preferred route ────────────────────────────

def test_monid_doc_states_the_order_and_the_cli_limits():
    text = (ROOT / "docs" / "MONID.md").read_text()
    assert "preferred" in text.lower() and "monid_run" in text and "monid run" in text
    assert "maxCost" in text and "idempotencyKey" in text and "spend.py run-args" in text


@pytest.mark.parametrize("skill", ["seo-tracker", "competitor-watch", "prospecting"])
def test_paid_skills_point_at_the_monid_doc(skill):
    assert "docs/MONID.md" in (ROOT / "skills" / skill / "SKILL.md").read_text()


def test_seo_tracker_prefers_monid_for_dataforseo():
    text = (ROOT / "skills" / "seo-tracker" / "SKILL.md").read_text()
    assert "preferred" in text.lower() and "spend.py run-args" in text


def test_news_monitoring_offers_monid_as_an_opt_in():
    text = (ROOT / "skills" / "news-monitoring" / "SKILL.md").read_text()
    assert "monid" in text.lower() and "opt" in text.lower() and "spend.py reserve" in text


# ── shipped MCP connection and setup help ───────────────────────────────────

def test_claude_code_plugin_ships_the_monid_mcp_url_only():
    data = json.loads((ROOT / ".mcp.json").read_text())
    server = data["mcpServers"]["monid"]
    assert server == {"type": "http", "url": "https://mcp.monid.ai/v1"}   # OAuth: no headers, no key


def test_shipped_mcp_file_holds_no_credentials():
    text = (ROOT / ".mcp.json").read_text().lower()
    for word in ("authorization", "bearer", "token", "key", "secret", "headers"):
        assert word not in text


def _setup(monkeypatch, capsys, *argv, hermes=False):
    import chief_of_staff
    import plugin_secrets

    monkeypatch.setattr(plugin_secrets, "under_hermes", lambda: hermes)
    assert chief_of_staff.main(["monid-setup", *argv]) == 0
    return capsys.readouterr().out


def test_setup_under_hermes_gives_the_config_block_and_login(monkeypatch, capsys):
    out = json.loads(_setup(monkeypatch, capsys, hermes=True))
    assert out["agent"] == "hermes"
    assert "url: https://mcp.monid.ai/v1" in out["config_yaml"] and "auth: oauth" in out["config_yaml"]
    assert "trust: untrusted" in out["config_yaml"]
    assert "hermes mcp login monid" in " ".join(out["steps"])


def test_setup_outside_hermes_points_at_the_bundled_connection(monkeypatch, capsys):
    out = json.loads(_setup(monkeypatch, capsys))
    assert out["agent"] == "claude-code"
    assert ".mcp.json" in " ".join(out["steps"]) and "/mcp" in " ".join(out["steps"])


def test_setup_always_lists_the_cli_fallback(monkeypatch, capsys):
    out = json.loads(_setup(monkeypatch, capsys))
    assert any("@monid-ai/cli" in s for s in out["cli_fallback"])


def test_setup_summary_is_human_readable_and_writes_nothing(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    out = _setup(monkeypatch, capsys, "--summary", hermes=True)
    assert "hermes mcp login monid" in out and "mcp.monid.ai" in out
    assert list(tmp_path.iterdir()) == []


# ── review regressions ──────────────────────────────────────────────────────

from datetime import datetime, timedelta, timezone  # noqa: E402


def test_run_args_refuses_an_expired_envelope(config, monkeypatch):  # noqa: F811
    _, res = _reserve(config)
    later = datetime.now(timezone.utc) + timedelta(days=400)
    monkeypatch.setattr(spend, "_now", lambda: later)
    with pytest.raises(spend.SpendRefused) as exc:
        spend.monid_run_args(config, res["reservation_id"])
    assert exc.value.code == "expired"


def test_run_args_refuses_an_exhausted_envelope(config):  # noqa: F811
    env_id = _approved(config, cap=50)
    first = spend.reserve(config, env_id, "sg-fintech-leads", 1, endpoint="serp")
    second = spend.reserve(config, env_id, "sg-fintech-leads", 1, endpoint="serp")
    spend.record(config, first["reservation_id"], actual=1000)          # overrun exhausts it
    with pytest.raises(spend.SpendRefused) as exc:
        spend.monid_run_args(config, second["reservation_id"])
    assert exc.value.code == "cap_exceeded"


def test_run_args_refuses_a_non_monid_envelope(tmp_path):
    from test_notion_mirror import _config
    import state_db

    cfg = _config(tmp_path, notion="spend:\n  currency: USD\n  exa:\n    monthly_cap: 100\n")
    env = spend.propose(cfg, "exa", "p", "topic-a", 10, "USD")
    state_db.approve_pending_action(cfg, env["id"], approver="op", reason="ok")
    res = spend.reserve(cfg, env["id"], "topic-a", 1, endpoint="/search")
    with pytest.raises(spend.SpendRefused) as exc:
        spend.monid_run_args(cfg, res["reservation_id"])
    assert exc.value.code == "not_monid"


def test_run_args_refuses_a_non_usd_envelope(tmp_path):
    from test_notion_mirror import _config
    import state_db

    cfg = _config(tmp_path, notion="spend:\n  currency: SGD\n  monid:\n    monthly_cap: 100\n")
    env = spend.propose(cfg, "monid", "p", "topic-a", 10, "SGD")
    state_db.approve_pending_action(cfg, env["id"], approver="op", reason="ok")
    res = spend.reserve(cfg, env["id"], "topic-a", 1, endpoint="/serp")
    with pytest.raises(spend.SpendRefused) as exc:
        spend.monid_run_args(cfg, res["reservation_id"])
    assert exc.value.code == "currency_mismatch" and "USD" in exc.value.message


def test_run_args_reports_currency(config):  # noqa: F811
    _, res = _reserve(config)
    assert spend.monid_run_args(config, res["reservation_id"])["currency"] == "USD"


# ── the Claude Code guard on the plugin's own Monid connection ──────────────

import monid_guard  # noqa: E402

PLUGIN_TOOL = "mcp__plugin_chief-of-staff_monid__monid_run"


def test_guard_allows_a_run_inside_its_reservation(config):  # noqa: F811
    env_id, res = _reserve(config, estimate=0.5)
    reason = monid_guard.check(config, PLUGIN_TOOL, {"provider": "dataforseo", "endpoint": "/serp/google-organic",
                                                     "maxCost": 0.5, "idempotencyKey": res["reservation_id"],
                                                     "tag": env_id})
    assert reason is None


@pytest.mark.parametrize("change, word", [
    ({"idempotencyKey": None}, "reservation"),
    ({"idempotencyKey": "res_made_up"}, "reservation"),
    ({"maxCost": None}, "maxCost"),
    ({"maxCost": 0.51}, "maxCost"),
])
def test_guard_denies_runs_outside_a_reservation(config, change, word):  # noqa: F811
    env_id, res = _reserve(config, estimate=0.5)
    tool_input = {"provider": "dataforseo", "endpoint": "/serp/google-organic", "maxCost": 0.5,
                  "idempotencyKey": res["reservation_id"], "tag": env_id}
    tool_input.update(change)
    tool_input = {k: v for k, v in tool_input.items() if v is not None}
    reason = monid_guard.check(config, PLUGIN_TOOL, tool_input)
    assert reason and word in reason


def test_guard_denies_after_the_reservation_was_recorded(config):  # noqa: F811
    env_id, res = _reserve(config)
    spend.record(config, res["reservation_id"], actual=0.4, run_id="r1")
    assert monid_guard.check(config, PLUGIN_TOOL, {"maxCost": 0.5, "idempotencyKey": res["reservation_id"]})


def test_guard_denies_without_a_configured_install():
    assert "Chief of Staff" in monid_guard.check(None, PLUGIN_TOOL, {"maxCost": 1, "idempotencyKey": "x"})


def test_guard_ignores_other_tools(config):  # noqa: F811
    assert monid_guard.check(config, "mcp__plugin_chief-of-staff_monid__monid_discover", {}) is None


def test_guard_main_emits_a_deny_decision_and_fails_closed(monkeypatch, capsys):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"tool_name": PLUGIN_TOOL, "tool_input": {}})))
    monkeypatch.setattr(monid_guard, "_load_config", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert monid_guard.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_plugin_ships_the_guard_hook():
    manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    hooks = json.loads((ROOT / manifest["hooks"].removeprefix("./")).read_text())
    pre = hooks["hooks"]["PreToolUse"]
    assert any(PLUGIN_TOOL in entry["matcher"] for entry in pre)
    command = pre[0]["hooks"][0]["command"]
    assert "monid_guard" in command and "CLAUDE_PLUGIN_ROOT" in command


def test_guard_wrapper_fails_closed_without_the_venv(tmp_path):
    import shutil
    import subprocess

    fake = tmp_path / "plugin"
    (fake / "shared" / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "shared" / "scripts" / "monid_guard.sh", fake / "shared" / "scripts")
    r = subprocess.run(["sh", str(fake / "shared" / "scripts" / "monid_guard.sh")], input="{}",
                       capture_output=True, text=True, env={"CLAUDE_PLUGIN_ROOT": str(fake), "PATH": "/usr/bin:/bin"})
    assert r.returncode == 2 and "venv" in r.stderr


# ── setup detection ─────────────────────────────────────────────────────────

def test_setup_detects_a_hermes_install_from_its_home(monkeypatch, capsys, tmp_path):
    import chief_of_staff
    import plugin_secrets

    home = tmp_path / "hermes"
    (home / "plugins").mkdir(parents=True)
    (home / "config.yaml").write_text("{}")
    monkeypatch.setattr(plugin_secrets, "under_hermes", lambda: False)
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(home))
    assert chief_of_staff.main(["monid-setup"]) == 0
    assert json.loads(capsys.readouterr().out)["agent"] == "hermes"


def test_setup_agent_flag_overrides(monkeypatch, capsys):
    import chief_of_staff
    import plugin_secrets

    monkeypatch.setattr(plugin_secrets, "under_hermes", lambda: True)
    assert chief_of_staff.main(["monid-setup", "--agent", "claude-code"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["agent"] == "claude-code"
    assert "plugin:chief-of-staff:monid" in " ".join(out["steps"])


# ── referral link, always disclosed ─────────────────────────────────────────

import monid_setup  # noqa: E402

REF = "https://monid.ai/?fpr=lim-79472a&fp_sid=cos"


def _disclosed_near(text: str, url: str) -> bool:
    """Every occurrence of the referral link has a disclosure within the same paragraph."""
    paragraphs = text.split("\n\n")
    hits = [p for p in paragraphs if url in p]
    return bool(hits) and all("referral" in p.lower() and "commission" in p.lower() for p in hits)


@pytest.mark.parametrize("path", ["docs/MONID.md", "README.md"])
def test_referral_link_is_used_and_disclosed(path):
    assert _disclosed_near((ROOT / path).read_text(), REF)


def test_readme_growth_section_points_to_monid_signup():
    """The first place a reader meets Monid offers the sign-up link, disclosed, plus a plain alternative."""
    text = (ROOT / "README.md").read_text()
    section = text.split("## 📈 Skills that grow the business", 1)[1].split("\n## ", 1)[0]
    assert REF in section and "https://monid.ai)" in section
    assert _disclosed_near(section, REF)
    assert "docs/MONID.md" in section


def test_setup_output_carries_the_disclosed_link(monkeypatch, capsys):
    out = json.loads(_setup(monkeypatch, capsys))
    assert out["signup"]["url"] == REF
    assert "commission" in out["signup"]["disclosure"].lower()
    assert out["signup"]["plain_url"] == "https://monid.ai"
    text = monid_setup.render(out)
    assert REF in text and "commission" in text.lower()


def test_referral_code_never_touches_the_mcp_connection():
    assert "fpr=" not in (ROOT / ".mcp.json").read_text()
    assert "fpr=" not in monid_setup.MONID_MCP_URL and "fpr=" not in monid_setup.HERMES_CONFIG


def test_catalog_disclosure_mentions_the_referral():
    text = (ROOT / "docs" / "HERMES_CATALOG.md").read_text()
    entry = text.split("description:", 1)[1].split("\n", 1)[0]
    assert "referral" in entry.lower()


def test_no_undisclosed_referral_links_anywhere():
    import subprocess

    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    for rel in files:
        path = ROOT / rel
        if path.suffix not in (".md", ".py", ".yaml", ".json") or rel.startswith("tests/"):
            continue
        text = path.read_text(errors="ignore")
        if "fpr=" in text and path.suffix == ".md":
            assert _disclosed_near(text, REF), rel
