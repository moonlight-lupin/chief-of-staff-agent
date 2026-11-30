#!/usr/bin/env python3
"""Red tests for the Monid PreToolUse guard — reporter findings 1 and 2
(field feedback 2026-11-30, reproduction confirmed against b7ee8ae).

Finding 1: with a valid open reservation, the guard accepted maxCost=-1 and
maxCost="NaN" (float('NaN') parses; NaN and negative comparisons against a
positive reservation are False).

Finding 2: the guard checked only the reservation id and the cost ceiling; the
submitted endpoint and tag were never compared against the reservation, so an
otherwise-valid reservation could be pointed at any endpoint or tag.

Each test here is the fixed contract: strict money parsing (finite, non-negative,
string forms allowed, booleans rejected, zero allowed) and hard endpoint/tag
binding to the reservation (absent = denied).
"""
from __future__ import annotations


import monid_guard
import spend
import pytest
from test_notion_mirror import _config
from test_spend_envelopes import SPEND, _approved

TOOL = "mcp__plugin_chief-of-staff_monid__monid_run"


@pytest.fixture
def config(tmp_path):
    return _config(tmp_path, notion=SPEND)


@pytest.fixture
def reservation(config):  # config comes from the fixture above
    env = _approved(config, cap=5, endpoints=["allowed"])
    res = spend.reserve(config, env, "sg-fintech-leads", 0.5, endpoint="allowed",
                        provider_slug="dataforseo")
    return res


def _base(reservation, **over):
    args = {"idempotencyKey": reservation["reservation_id"], "maxCost": 0.5,
            "endpoint": "allowed", "tag": reservation["envelope_id"],
            "provider": "dataforseo"}
    args.update(over)
    return args


def test_valid_call_passes(config, reservation):
    assert monid_guard.check(config, TOOL, _base(reservation)) is None


def test_over_budget_still_denied(config, reservation):
    assert monid_guard.check(config, TOOL, _base(reservation, maxCost=0.51)) is not None


# ── provider binding (2026-11-30 feedback round 2) ──────────────────────────

def test_wrong_provider_denied(config, reservation):
    deny = monid_guard.check(config, TOOL, _base(reservation, provider="other provider"))
    assert deny is not None and "provider" in deny.lower()


def test_absent_provider_denied(config, reservation):
    args = _base(reservation)
    del args["provider"]
    deny = monid_guard.check(config, TOOL, args)
    assert deny is not None and "provider" in deny.lower()


def test_non_string_provider_denied(config, reservation):
    assert monid_guard.check(config, TOOL, _base(reservation, provider=123)) is not None


def test_provider_slug_is_stored_on_the_reservation(config, reservation):
    assert spend._load_ledger(config)["reservations"][reservation["reservation_id"]]["provider_slug"] \
        == "dataforseo"


def test_legacy_reservation_without_slug_is_refused(config):
    # Reservations made before provider binding carry no slug: fail closed,
    # whatever the submitted provider.
    from test_spend_envelopes import config as _config
    env = _approved(config, cap=5, endpoints=["allowed"])
    res = spend.reserve(config, env, "sg-fintech-leads", 0.5, endpoint="allowed")
    assert res["reservation_id"]
    deny = monid_guard.check(config, TOOL, {"idempotencyKey": res["reservation_id"], "maxCost": 0.5,
                                            "endpoint": "allowed", "tag": env,
                                            "provider": "dataforseo"})
    assert deny is not None and "re-reserve" in deny.lower()


# ── finding 1: money parsing ────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [-1, -0.01, "NaN", "nan", "Infinity", "-Infinity",
                                 "inf", "-inf", float("inf"), float("-inf"),
                                 float("nan"), True, False, "0.5x", "", "  ", object(),
                                 None] + ([10 ** 309] if 10 ** 309 != float("inf") else []))
def test_invalid_maxCost_denied(config, reservation, bad):
    deny = monid_guard.check(config, TOOL, _base(reservation, maxCost=bad))
    assert deny is not None, f"maxCost={bad!r} must be denied"


def test_string_maxCost_parsed(config, reservation):
    assert monid_guard.check(config, TOOL, _base(reservation, maxCost="0.4")) is None


def test_integer_maxCost_parsed(config, reservation):
    assert monid_guard.check(config, TOOL, _base(reservation, maxCost=0)) is None


def test_string_cap_of_exactly_the_reservation_allowed(config, reservation):
    assert monid_guard.check(config, TOOL, _base(reservation, maxCost="0.50")) is None


def test_missing_maxCost_denied(config, reservation):
    assert monid_guard.check(config, TOOL, _base(reservation, maxCost=None)) is not None


# ── finding 2: endpoint and tag binding ─────────────────────────────────────

def test_wrong_endpoint_denied(config, reservation):
    deny = monid_guard.check(config, TOOL, _base(reservation, endpoint="other"))
    assert deny is not None and "endpoint" in deny.lower()


def test_absent_endpoint_denied(config, reservation):
    args = _base(reservation)
    del args["endpoint"]
    deny = monid_guard.check(config, TOOL, args)
    assert deny is not None and "endpoint" in deny.lower()


def test_wrong_tag_denied(config, reservation):
    deny = monid_guard.check(config, TOOL, _base(reservation, tag="other"))
    assert deny is not None and "tag" in deny.lower()


def test_absent_tag_denied(config, reservation):
    args = _base(reservation)
    del args["tag"]
    deny = monid_guard.check(config, TOOL, args)
    assert deny is not None and "tag" in deny.lower()


def test_exact_ceiling_no_tolerance_window(config, reservation):
    # The reserved value is provider-rounded; anything above it is refused, so
    # no +epsilon window lets a zero-dollar (or any) reservation widen.
    assert monid_guard.check(config, TOOL, _base(reservation, maxCost=0.5)) is None
    assert monid_guard.check(config, TOOL,
                             _base(reservation, maxCost="0.5000000001")) is not None


def test_padded_endpoint_denied(config, reservation):
    assert monid_guard.check(config, TOOL, _base(reservation, endpoint=" allowed ")) is not None


def test_padded_tag_denied(config, reservation):
    assert monid_guard.check(config, TOOL, _base(reservation, tag=reservation["envelope_id"] + " ")) is not None


def test_padded_idempotency_key_denied(config, reservation):
    # A padded key would reach Monid as a different idempotency key: the run
    # could repeat against one reservation. The lookup is exact, so it denies.
    assert monid_guard.check(
        config, TOOL, {"idempotencyKey": reservation["reservation_id"] + " ", "maxCost": 0.5,
                       "endpoint": "allowed", "tag": reservation["envelope_id"]}) is not None


def test_non_string_endpoint_and_tag_denied(config, reservation):
    # str() coercion would let a numeric endpoint/tag equal to the reserved
    # text pass; identifiers must be actual strings.
    assert monid_guard.check(config, TOOL, _base(reservation, **{"endpoint": 123})) is not None
    assert monid_guard.check(config, TOOL, _base(reservation, **{"tag": 123})) is not None
