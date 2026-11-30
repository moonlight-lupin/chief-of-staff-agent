#!/usr/bin/env python3
"""Live-dialect contract for Google's Workspace MCP servers (measured 2026-11-30).

Fixtures in this file are REDUCED COPIES OF REAL SERVER PAYLOADS captured in a
live verification run against gmailmcp.googleapis.com on a service account with
domain-wide delegation (see docs/google-mcp-live-connection.md). They pin:

* the capability contract — every tools/call carries params._meta with the
  elicitation capability, and WITHOUT io.modelcontextprotocol/protocolVersion
  (with that key the server answers -32020, measured live);
* the content-stripping behaviour for a capability-less or unapproved client
  (``omittedContent`` with ``DATA_PROTECTION_POLICY``) is returned as data,
  never confused with an error or a prompt;
* the LIVE approval dialect — ``inputRequiredResult`` inside
  ``structuredContent`` with ``elicitRequest``, ``enumSchema``/``enumList``
  and a nested ``requestState`` — is normalized into the documented top-level
  shape that :func:`prompt_from_result` parses;
* the retry after an accepted choice carries requestState and inputResponses
  as top-level params fields next to ``_meta``;
* the documented top-level shape (developers.google.com sample) still parses.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any, Mapping
from unittest.mock import patch

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SHARED_SCRIPTS = PLUGIN_ROOT / "shared" / "scripts"
if str(SHARED_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SHARED_SCRIPTS))

import google_mcp_transport as gmt  # noqa: E402
import workspace_guardrails as wg  # noqa: E402

TOKEN = "ya29.t...LIVE"


# ── capture-faithful fixtures (reduced live payloads, 2026-11-30) ───────────

LIVE_STATE = json.dumps({"elicitationId": "elicitations/30abaa19-7046-4d53-9eb1-2edf93d1b3a8",
                         "requestBinding": "AVkL8YAKqQ3GkzMEQmcmkJH-xXm4GmBoU1E"})

LIVE_IRR = {
    "inputRequiredResult": {
        "metadata": {
            "isConfirmation": True,
            "title": "Use this data?",
            "icons": [{"src": "https://www.gstatic.com/images/branding/productlogos/gmail_2020q4/v11/192px.svg",
                       "mimeType": "image/svg+xml", "sizes": ["192x192"], "theme": "light"}],
        },
        "inputRequests": {
            "approval_choice": {
                "elicitRequest": {
                    "message": ("To answer your request, this agent needs permission to read "
                                "**3 external items**: **\"Action required: add business phone\"**. "
                                "Do you want to allow this?"),
                    "requestedSchema": {
                        "approval_choice": {
                            "enumSchema": {
                                "title": "Allow this app to use search_threads?",
                                "enumList": ["ALLOW_ONCE", "ALLOW_TOOL_ALWAYS", "DENY_ONCE"],
                                "enumNames": ["Allow once", "Always allow this tool", "Don't allow"],
                                "singleSelect": {"defaultItem": "DENY_ONCE"},
                            },
                        },
                    },
                    "requiredFields": ["approval_choice"],
                },
            },
        },
        "resultType": gmt.LIVE_RESULT_INPUT_REQUIRED,
        "requestState": LIVE_STATE,
    },
}


def live_challenge_response() -> dict[str, Any]:
    """A real tools/call response carrying the live approval dialect.

    The wrapper appears both in ``structuredContent`` and as JSON text, as the
    server sends it.
    """
    result = {"content": [{"type": "text", "text": json.dumps(LIVE_IRR)}],
              "structuredContent": copy.deepcopy(LIVE_IRR)}
    return {"jsonrpc": "2.0", "id": 1, "result": result}


class FakeTransport:
    """Records calls and replays canned ``tools/call`` results."""

    def __init__(self, hostname="gmailmcp.googleapis.com"):
        self._hostname = hostname
        self.results: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []

    def add(self, *results: dict[str, Any]):
        self.results.extend(copy.deepcopy(results))

    def host(self, server: str) -> str:  # mirrors GoogleMCPTransport.host
        return self._hostname

    def call_tool(self, server: str, name: str, arguments: Mapping[str, Any], *, read_only: bool,
                  request_state: Any = None, input_responses: Mapping[str, Any] | None = None) -> dict[str, Any]:
        self.calls.append({"server": server, "name": name, "arguments": copy.deepcopy(dict(arguments)),
                           "read_only": read_only,
                           "request_state": copy.deepcopy(request_state),
                           "input_responses": copy.deepcopy(input_responses)})
        if not self.results:
            raise AssertionError("unexpected extra tools/call")
        return self.results.pop(0)


class RecordingConfirmer:
    def __init__(self, choice: str | None):
        self.choice = choice
        self.prompts: list[gmt.GoogleConfirmationRequired] = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.choice


# ── capability contract ─────────────────────────────────────────────────────

def test_base_meta_has_no_protocol_version():
    tp = gmt.GoogleMCPTransport(lambda: TOKEN, client_version="0.10.1")
    meta = tp.base_meta()
    assert "io.modelcontextprotocol/protocolVersion" not in meta
    assert meta["io.modelcontextprotocol/clientCapabilities"] == {"elicitation": {"form": {}}}
    assert meta["io.modelcontextprotocol/clientInfo"]["name"] == gmt.CLIENT_NAME


def test_call_tool_declares_capability(http=None):  # cross-reference only:
    """HTTP-shape coverage lives in TestRequestShape (test_google_mcp_workspace):
    those meta assertions pin the live contract (capability present,
    protocolVersion absent)."""

# ── normalization ───────────────────────────────────────────


def test_unwrap_live_dialect():
    view = gmt.unwrap_input_required(live_challenge_response()["result"])
    assert view is not None
    assert view["resultType"] == "input_required"
    assert view["requestState"] == LIVE_STATE
    assert view["_meta"] == {}
    req = view["inputRequests"]["approval_choice"]
    assert req["method"] == "elicitation/create"
    assert req["params"]["mode"] == "form"
    field = req["params"]["requestedSchema"]["properties"]["approval_choice"]
    assert field["title"] == "Allow this app to use search_threads?"
    assert field["enum"] == ["ALLOW_ONCE", "ALLOW_TOOL_ALWAYS", "DENY_ONCE"]
    assert field["enumNames"] == ["Allow once", "Always allow this tool", "Don't allow"]


def test_unwrap_documented_shape_unchanged():
    result = {"resultType": "input_required",
              "inputRequests": {"approval_choice": {"method": "elicitation/create",
                                                    "params": {"mode": "form", "message": "Preview",
                                                               "requestedSchema": {"type": "object",
                                                                                   "properties": {
                                                                                       "approval_choice": {
                                                                                           "title": "Allow?",
                                                                                           "enum": ["ALLOW_ONCE", "DENY_ONCE"],
                                                                                           "enumNames": ["Allow once", "Don't allow"]}}}}}},
              "requestState": '{"elicitationId":"x"}'}
    view = gmt.unwrap_input_required(result)
    assert view is None  # documented shape needs no normalization


def test_unwrap_stripped_content_is_not_a_prompt():
    # Real capture: Gmail search_threads with a data-protection policy stripping
    # every thread for a capability-less or unapproved client.
    result = {"content": [{"type": "text", "text": json.dumps(
        {"nextPageToken": "13399895248925268663", "resultCountEstimate": "201",
         "omittedContent": {"omittedReasonCounts": [{"reason": "DATA_PROTECTION_POLICY",
                                                     "omittedCount": 3}]}})}],
        "structuredContent": {"nextPageToken": "13399895248925268663", "resultCountEstimate": "201",
                              "omittedContent": {"omittedReasonCounts": [
                                  {"reason": "DATA_PROTECTION_POLICY", "omittedCount": 3}]}}}
    assert gmt.unwrap_input_required(result) is None


# ── the confirmation round trip on the live dialect ─────────────────────────


def test_call_tool_confirmed_live_dialect_round_trip():
    completed = {"content": [], "structuredContent": {
        "threads": [{"id": "1a21a21fa06f2955", "messages": [{"subject": "Welcome"}]}],
        "resultCountEstimate": "201"}}
    tp = FakeTransport()
    tp.add(live_challenge_response()["result"], completed)
    conf = RecordingConfirmer("ALLOW_ONCE")

    payload = gmt.call_tool_confirmed(tp, "gmail", "search_threads", {"pageSize": 3},
                                      read_only=True, confirmer=conf, allow_persistent=False)

    assert conf.prompts, "the live challenge must surface as a prompt"
    prompt = conf.prompts[0]
    assert prompt.title == "Allow this app to use search_threads?"
    # persistent choice withheld without the operator's opt-in
    assert [cid for cid, _ in prompt.offered] == ["ALLOW_ONCE", "DENY_ONCE"]
    assert payload == completed["structuredContent"]

    first, retry = tp.calls
    assert first["request_state"] is None and first["input_responses"] is None
    assert retry["request_state"] == LIVE_STATE
    assert retry["input_responses"] == {"approval_choice": {"action": "accept",
                                                            "content": {"approval_choice": "ALLOW_ONCE"}}}
    assert retry["arguments"] == first["arguments"] == {"pageSize": 3}


def test_call_tool_confirmed_without_confirmer_raises():
    tp = FakeTransport()
    tp.add(live_challenge_response()["result"])
    with pytest.raises(gmt.GoogleConfirmationRequired) as excinfo:
        gmt.call_tool_confirmed(tp, "gmail", "search_threads", {"pageSize": 3}, read_only=True)
    assert excinfo.value.request_state == LIVE_STATE
    assert excinfo.value.field_key == "approval_choice"


def test_call_tool_confirmed_persistent_choice_needs_opt_in():
    tp = FakeTransport()
    tp.add(live_challenge_response()["result"])
    conf = RecordingConfirmer("ALLOW_TOOL_ALWAYS")
    with pytest.raises(gmt.ConfirmationChoiceRefused):
        gmt.call_tool_confirmed(tp, "gmail", "search_threads", {"pageSize": 3},
                                read_only=True, confirmer=conf, allow_persistent=False)


def test_live_prompt_offers_persistent_choice_with_opt_in():
    tp = FakeTransport()
    tp.add(live_challenge_response()["result"],
           {"content": [], "structuredContent": {"threads": [{"id": "t-1"}]}})
    conf = RecordingConfirmer("ALLOW_TOOL_ALWAYS")
    payload = gmt.call_tool_confirmed(tp, "gmail", "search_threads", {"pageSize": 3},
                                      read_only=True, confirmer=conf, allow_persistent=True)
    assert conf.prompts[0].offered  # the snapshot included the persistent choice
    assert payload == {"threads": [{"id": "t-1"}]}
