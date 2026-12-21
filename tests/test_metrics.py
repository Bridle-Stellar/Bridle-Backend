"""GET /metrics and what feeds it (app/metrics.py)."""

import pytest
from prometheus_client.parser import text_string_to_metric_families
from stellar_sdk import Keypair

from app.deps import get_app_settings
from app.main import app
from app.metrics import TimedRpc
from tests.conftest import ALLOWLISTED_DESTINATION, OTHER_DESTINATION, TEST_API_KEY, make_settings, sign_entry


def _samples(text: str) -> dict:
    out: dict = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            out[(sample.name, tuple(sorted(sample.labels.items())))] = sample.value
    return out


async def _scrape(client) -> dict:
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    return _samples(response.text)


def _value(samples: dict, name: str, **labels) -> float:
    return samples.get((name, tuple(sorted(labels.items()))), 0.0)


def _delta(before: dict, after: dict, name: str, **labels) -> float:
    """Change in one series between two scrapes (counters are process-wide,
    so tests assert deltas, never absolute values)."""
    return _value(after, name, **labels) - _value(before, name, **labels)


async def test_metrics_requires_an_api_key(client):
    assert (await client.get("/metrics", headers={"X-API-Key": ""})).status_code == 401


async def test_metrics_accepts_a_bearer_token(client):
    response = await client.get("/metrics", headers={"X-API-Key": "", "Authorization": f"Bearer {TEST_API_KEY}"})
    assert response.status_code == 200


async def test_metrics_can_be_disabled(client):
    settings = make_settings(metrics_enabled=False)
    app.dependency_overrides[get_app_settings] = lambda: settings
    assert (await client.get("/metrics")).status_code == 404


async def test_http_requests_are_counted_by_route_template(client):
    before = await _scrape(client)
    await client.get("/transactions/does-not-exist")
    after = await _scrape(client)
    labels = {"method": "GET", "route": "/transactions/{transaction_id}", "status": "404"}
    assert _value(after, "bridle_http_requests_total", **labels) == _value(before, "bridle_http_requests_total", **labels) + 1
    assert not any("does-not-exist" in str(key) for key in after)  # never a raw ID as a label


async def test_spend_decisions_are_counted(client):
    agent = Keypair.random()
    before = await _scrape(client)

    # one rejection (not allowlisted) ...
    await client.post(
        "/relay/prepare", json={"agent_public_key": agent.public_key, "destination": OTHER_DESTINATION, "amount": "10", "token": "native"}
    )
    # ... and one approval
    prepared = (
        await client.post(
            "/relay/prepare",
            json={"agent_public_key": agent.public_key, "destination": ALLOWLISTED_DESTINATION, "amount": "10", "token": "native"},
        )
    ).json()
    submit = await client.post(
        "/relay/submit",
        json={
            "agent_public_key": agent.public_key,
            "destination": ALLOWLISTED_DESTINATION,
            "amount": "10",
            "token": "native",
            "spend_auth_entry_xdr": sign_entry(prepared["spend_auth_entry_xdr"], agent),
            "transfer_auth_entry_xdr": sign_entry(prepared["transfer_auth_entry_xdr"], agent),
        },
    )
    assert submit.status_code == 200

    after = await _scrape(client)
    rejected = {"outcome": "rejected", "reason": "destination_not_allowlisted"}
    approved = {"outcome": "approved", "reason": "none"}
    assert _value(after, "bridle_spend_decisions_total", **rejected) - _value(before, "bridle_spend_decisions_total", **rejected) == 1
    assert _value(after, "bridle_spend_decisions_total", **approved) - _value(before, "bridle_spend_decisions_total", **approved) == 1


async def test_metrics_never_contain_secrets_or_addresses(client):
    text = (await client.get("/metrics")).text
    assert TEST_API_KEY not in text
    assert ALLOWLISTED_DESTINATION not in text


async def test_timed_rpc_records_latency_and_errors():
    class FakeServer:
        sync_attr = "plain"

        async def get_network(self):
            return "ok"

        async def get_events(self):
            raise ConnectionError("down")

        def not_a_coroutine(self):
            return 42

    from prometheus_client import REGISTRY

    def count(name, method):
        return REGISTRY.get_sample_value(name, {"method": method}) or 0.0

    timed = TimedRpc(FakeServer())
    calls_before = count("bridle_rpc_request_duration_seconds_count", "get_network")
    errors_before = count("bridle_rpc_errors_total", "get_events")

    assert await timed.get_network() == "ok"
    with pytest.raises(ConnectionError):
        await timed.get_events()
    assert timed.not_a_coroutine() == 42  # sync methods pass through unwrapped
    assert timed.sync_attr == "plain"

    assert count("bridle_rpc_request_duration_seconds_count", "get_network") == calls_before + 1
    assert count("bridle_rpc_errors_total", "get_events") == errors_before + 1


async def test_known_requests_move_counters_and_histogram_by_exact_amounts(client):
    """Issue #47: a known set of requests moves each series by exactly the
    number of times it happened -- per-route HTTP counter and latency
    histogram, and the rejected-spend counter (approved untouched)."""
    agent = Keypair.random()
    before = await _scrape(client)
    for transaction_id in ("missing-one", "missing-two", "missing-three"):
        assert (await client.get(f"/transactions/{transaction_id}")).status_code == 404
    for _ in range(2):
        rejected = await client.post(
            "/relay/prepare",
            json={"agent_public_key": agent.public_key, "destination": OTHER_DESTINATION, "amount": "10", "token": "native"},
        )
        assert rejected.status_code == 403
    after = await _scrape(client)
    http_labels = {"method": "GET", "route": "/transactions/{transaction_id}", "status": "404"}
    assert _delta(before, after, "bridle_http_requests_total", **http_labels) == 3
    histogram_labels = {"method": "GET", "route": "/transactions/{transaction_id}"}
    assert _delta(before, after, "bridle_http_request_duration_seconds_count", **histogram_labels) == 3
    prepare_labels = {"method": "POST", "route": "/relay/prepare", "status": "403"}
    assert _delta(before, after, "bridle_http_requests_total", **prepare_labels) == 2
    rejected_labels = {"outcome": "rejected", "reason": "destination_not_allowlisted"}
    assert _delta(before, after, "bridle_spend_decisions_total", **rejected_labels) == 2
    approved_labels = {"outcome": "approved", "reason": "none"}
    assert _delta(before, after, "bridle_spend_decisions_total", **approved_labels) == 0
    for raw_id in ("missing-one", "missing-two", "missing-three"):
        assert not any(raw_id in str(key) for key in after)


async def test_bridle_metrics_have_no_high_cardinality_labels(client):
    """Every bridle_* series uses only its small, fixed label set, and route
    labels are templates (or "unmatched"), never concrete paths/IDs."""
    await client.get("/transactions/some-raw-id")
    text = (await client.get("/metrics")).text
    allowed_label_keys = {
        "bridle_http_requests": {"method", "route", "status"},
        "bridle_http_request_duration_seconds": {"method", "route", "le"},
        "bridle_spend_decisions": {"outcome", "reason"},
        "bridle_rpc_request_duration_seconds": {"method", "le"},
        "bridle_rpc_errors": {"method"},
    }
    seen = set()
    for family in text_string_to_metric_families(text):
        if not family.name.startswith("bridle_"):
            continue
        seen.add(family.name)
        allowed = allowed_label_keys[family.name.removesuffix("_created")]
        for sample in family.samples:
            assert set(sample.labels) <= allowed, (sample.name, sample.labels)
            if "route" in sample.labels:
                route = sample.labels["route"]
                assert route == "unmatched" or route.startswith("/")
                assert "some-raw-id" not in route
            if "method" in sample.labels and family.name.startswith("bridle_http"):
                assert sample.labels["method"] in {"GET", "POST", "PUT", "PATCH", "DELETE"}
            if "status" in sample.labels:
                assert sample.labels["status"].isdigit()
    assert {"bridle_http_requests", "bridle_http_request_duration_seconds"} <= seen
