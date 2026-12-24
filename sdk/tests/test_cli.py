"""The `bridle` budget CLI: status, check and preview against a fake relay."""

import io
import json

import httpx
import pytest

from bridle_sdk.cli import EXIT_FAILED, EXIT_OK, EXIT_RELAY_ERROR, EXIT_USAGE, main

RELAY = "http://relay.test"
ALLOWED = "GALLOWED"

POLICY = {
    "owner": "GOWNER",
    "agents": ["GAGENT"],
    "token": "CTOKEN",
    "daily_cap": 1000,
    "per_call_max": 300,
    "kill_switch_active": False,
    "allowlist": [{"destination": ALLOWED, "category": "api"}],
    "spent_today": 600,
    "remaining_today": 400,
    "period_start": "2026-12-22T00:00:00Z",
    "fetched_at": "2026-12-22T10:00:00Z",
}


class Relay:
    def __init__(self, status=200, body=None, error: Exception | None = None):
        self.status, self.body, self.error = status, POLICY if body is None else body, error
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error:
            raise self.error
        return httpx.Response(self.status, json=self.body)

    def transport(self):
        return httpx.MockTransport(self.handle)


def run(args, relay=None, env=None):
    relay = relay or Relay()
    out, err = io.StringIO(), io.StringIO()
    code = main(args, env={"BRIDLE_RELAY_URL": RELAY} if env is None else env, stdout=out, stderr=err, transport=relay.transport())
    return code, out.getvalue(), err.getvalue(), relay


def policy(**changes):
    return {**POLICY, **changes}


# -- status ---------------------------------------------------------------------


def test_status_prints_budget_and_exits_zero():
    code, out, _, relay = run(["status"])
    assert code == EXIT_OK
    assert "remaining today: 400" in out and "kill switch:     off" in out
    assert relay.requests[0].url.path == "/policy"
    assert relay.requests[0].url.params["fresh"] == "false"


def test_status_json():
    code, out, _, _ = run(["status", "--json"])
    data = json.loads(out)
    assert code == EXIT_OK
    assert data["spent_today"] == 600 and data["remaining_today"] == 400 and data["daily_cap"] == 1000
    assert data["kill_switch_active"] is False


def test_api_key_and_fresh_are_sent():
    code, _, _, relay = run(["status", "--fresh"], env={"BRIDLE_RELAY_URL": RELAY, "BRIDLE_API_KEY": "brdl_test"})
    assert code == EXIT_OK
    assert relay.requests[0].headers["X-API-Key"] == "brdl_test"
    assert relay.requests[0].url.params["fresh"] == "true"


def test_flags_override_environment():
    code, _, _, relay = run(
        ["status", "--relay-url", "http://other.test", "--api-key", "brdl_flag"],
        env={"BRIDLE_RELAY_URL": RELAY, "BRIDLE_API_KEY": "brdl_env"},
    )
    assert code == EXIT_OK
    assert relay.requests[0].url.host == "other.test"
    assert relay.requests[0].headers["X-API-Key"] == "brdl_flag"


# -- check ----------------------------------------------------------------------


def test_check_passes_when_budget_left():
    code, out, _, _ = run(["check"])
    assert code == EXIT_OK
    assert out.startswith("OK")


def test_check_fails_below_min_remaining():
    code, out, _, _ = run(["check", "--min-remaining", "500", "--json"])
    data = json.loads(out)
    assert code == EXIT_FAILED
    assert data["ok"] is False and data["problems"] == ["budget_below_minimum"]


def test_check_fails_when_budget_exhausted():
    code, out, _, _ = run(["check"], Relay(body=policy(spent_today=1000, remaining_today=0)))
    assert code == EXIT_FAILED
    assert out.startswith("FAIL")


def test_check_fails_on_kill_switch():
    code, out, _, _ = run(["check", "--json"], Relay(body=policy(kill_switch_active=True)))
    assert code == EXIT_FAILED
    assert json.loads(out)["problems"] == ["kill_switch_active"]


# -- preview --------------------------------------------------------------------


def test_preview_approved():
    code, out, _, _ = run(["preview", "250", "--destination", ALLOWED, "--json"])
    data = json.loads(out)
    assert code == EXIT_OK
    assert data["approved"] is True and data["reason"] is None
    assert data["spent_after"] == 850 and data["remaining_after"] == 150


def test_preview_without_destination_notes_allowlist_unchecked():
    code, out, _, _ = run(["preview", "100"])
    assert code == EXIT_OK
    assert "allowlist was not checked" in out


@pytest.mark.parametrize(
    ("args", "body", "reason"),
    [
        (["preview", "100", "--destination", ALLOWED], policy(kill_switch_active=True), "kill_switch_active"),
        (["preview", "100", "--destination", "GSTRANGER"], POLICY, "destination_not_allowlisted"),
        (["preview", "301", "--destination", ALLOWED], POLICY, "per_call_max_exceeded"),
        (["preview", "300", "--destination", ALLOWED], policy(spent_today=800, remaining_today=200), "daily_cap_exceeded"),
    ],
)
def test_preview_rejected(args, body, reason):
    code, out, _, _ = run([*args, "--json"], Relay(body=body))
    data = json.loads(out)
    assert code == EXIT_FAILED
    assert data["approved"] is False and data["reason"] == reason


def test_preview_rejected_text():
    code, out, _, _ = run(["preview", "301"])
    assert code == EXIT_FAILED
    assert out.startswith("REJECTED (per_call_max_exceeded)")


# -- errors ---------------------------------------------------------------------


def test_missing_relay_url_is_usage_error():
    code, _, err, relay = run(["status"], env={})
    assert code == EXIT_USAGE
    assert "BRIDLE_RELAY_URL" in err
    assert relay.requests == []


@pytest.mark.parametrize("amount", ["0", "-5", "abc"])
def test_bad_amount_is_usage_error(amount):
    with pytest.raises(SystemExit) as exc:
        run(["preview", amount])
    assert exc.value.code == EXIT_USAGE


def test_unknown_command_is_usage_error():
    with pytest.raises(SystemExit) as exc:
        run(["spend"])
    assert exc.value.code == EXIT_USAGE


@pytest.mark.parametrize(
    ("relay", "needle"),
    [
        (Relay(status=502, body={"detail": {"error": "policy_unavailable"}}), "502"),
        (Relay(status=401, body={"detail": "bad key"}), "API key"),
        (Relay(error=httpx.ConnectError("refused")), "Could not reach"),
        (Relay(body={"daily_cap": 1}), "missing"),
    ],
)
def test_relay_errors_exit_three(relay, needle):
    code, _, err, _ = run(["check"], relay)
    assert code == EXIT_RELAY_ERROR
    assert needle in err


def test_relay_error_json_goes_to_stdout():
    code, out, _, _ = run(["status", "--json"], Relay(status=500, body={}))
    assert code == EXIT_RELAY_ERROR
    assert json.loads(out)["error"] == "relay_error"
