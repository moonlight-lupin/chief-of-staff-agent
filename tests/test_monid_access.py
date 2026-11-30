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
    return env_id, spend.reserve(config, env_id, "sg-fintech-leads", estimate, endpoint=endpoint)


# ── run-args ────────────────────────────────────────────────────────────────

def test_mcp_args_carry_cap_key_and_tag(config):  # noqa: F811
    env_id, res = _reserve(config, estimate=0.5)
    args = spend.monid_run_args(config, res["reservation_id"])
    assert args["mcp"] == {"maxCost": 0.5, "idempotencyKey": res["reservation_id"], "tag": env_id}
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
