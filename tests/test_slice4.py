from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
import pytest
import redis

from app.clock import FakeClock, get_clock
from app.config import (
    AutoExtendConfig,
    LockingConfig,
    get_auto_extend_config,
    get_cache_config,
    get_locking_config,
)
from app.db import get_conn, init_db
from app.main import app

BASE_CLOSE_TIME = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)

_span_exporter = InMemorySpanExporter()
app.state.tracer_provider.add_span_processor(SimpleSpanProcessor(_span_exporter))


@pytest.fixture
def clean_env() -> Iterator[InMemorySpanExporter]:
    """Reset DB tables, Redis, dependency overrides, and captured OTel spans."""
    init_db()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE bid_events, bids, lots RESTART IDENTITY CASCADE")
        conn.commit()
    redis_client = redis.Redis.from_url(get_cache_config().redis_url, decode_responses=True)
    redis_client.flushdb()
    _span_exporter.clear()
    try:
        yield _span_exporter
    finally:
        app.dependency_overrides.clear()
        redis_client.flushdb()
        _span_exporter.clear()


def _create_lot(client: TestClient, starting_price: int = 15000) -> dict:
    resp = client.post(
        "/lots",
        json={
            "title": "2023 Porsche 911 GT3",
            "starting_price": starting_price,
            "close_time": BASE_CLOSE_TIME.isoformat(),
        },
    )
    assert resp.status_code == 201
    return resp.json()


def test_accepted_and_rejected_bids_recorded_in_chronological_timeline(
    clean_env: InMemorySpanExporter,
) -> None:
    """Timeline records accepted, auto-extended, and rejected bids in chronological order."""
    clock = FakeClock(BASE_CLOSE_TIME - timedelta(seconds=45))
    app.dependency_overrides[get_clock] = lambda: clock
    app.dependency_overrides[get_auto_extend_config] = lambda: AutoExtendConfig(
        enabled=True, window_seconds=30, extension_seconds=30
    )

    with TestClient(app) as client:
        lot = _create_lot(client, starting_price=15000)
        lot_id = lot["id"]

        # 1. Accepted bid outside auto-extend window
        r1 = client.post(f"/lots/{lot_id}/bids", json={"bidder_id": "dealer-1", "amount": 15000})
        assert r1.status_code == 201
        assert r1.json()["trace_id"] == r1.headers["X-Trace-Id"]

        # 2. Accepted bid inside auto-extend window (11:59:50 -> extends to 12:00:20)
        clock.set(BASE_CLOSE_TIME - timedelta(seconds=10))
        r2 = client.post(f"/lots/{lot_id}/bids", json={"bidder_id": "dealer-2", "amount": 15500})
        assert r2.status_code == 201
        assert r2.json()["extended"] is True

        # 3. Rejected tie bid (NOT_HIGHER_THAN_CURRENT)
        clock.set(BASE_CLOSE_TIME - timedelta(seconds=5))
        r3 = client.post(f"/lots/{lot_id}/bids", json={"bidder_id": "dealer-3", "amount": 15500})
        assert r3.status_code == 400
        assert "X-Trace-Id" in r3.headers

        # 4. Rejected bid after extended close_time (LOT_CLOSED)
        clock.set(BASE_CLOSE_TIME + timedelta(seconds=25))
        r4 = client.post(f"/lots/{lot_id}/bids", json={"bidder_id": "dealer-4", "amount": 16000})
        assert r4.status_code == 400

        timeline_resp = client.get(f"/lots/{lot_id}/timeline")
        assert timeline_resp.status_code == 200
        body = timeline_resp.json()

    assert body["total_events"] == 4
    assert body["accepted_count"] == 2
    assert body["rejected_count"] == 2
    assert body["lot"]["current_price"] == 15500
    assert body["lot"]["highest_bidder_id"] == "dealer-2"
    assert body["lot"]["extension_count"] == 1

    events = body["events"]
    assert [e["bidder_id"] for e in events] == ["dealer-1", "dealer-2", "dealer-3", "dealer-4"]
    assert [e["outcome"] for e in events] == ["ACCEPTED", "ACCEPTED", "REJECTED", "REJECTED"]

    assert events[0]["extended"] is False
    assert events[0]["bid_id"] == r1.json()["id"]
    assert events[0]["trace_id"] == r1.headers["X-Trace-Id"]

    assert events[1]["extended"] is True
    assert datetime.fromisoformat(events[1]["previous_close_time"]) == BASE_CLOSE_TIME
    assert datetime.fromisoformat(events[1]["new_close_time"]) == BASE_CLOSE_TIME + timedelta(
        seconds=20
    )

    assert events[2]["reason"] == "NOT_HIGHER_THAN_CURRENT"
    assert events[2]["bid_id"] is None
    assert events[2]["trace_id"] == r3.headers["X-Trace-Id"]

    assert events[3]["reason"] == "LOT_CLOSED"
    assert events[3]["bid_id"] is None


def test_below_starting_price_rejection_recorded(clean_env: InMemorySpanExporter) -> None:
    """First bid below starting price records REJECTED with BELOW_STARTING_PRICE."""
    clock = FakeClock(BASE_CLOSE_TIME - timedelta(minutes=5))
    app.dependency_overrides[get_clock] = lambda: clock

    with TestClient(app) as client:
        lot = _create_lot(client, starting_price=20000)
        resp = client.post(
            f"/lots/{lot['id']}/bids",
            json={"bidder_id": "dealer-low", "amount": 19000},
        )
        assert resp.status_code == 400

        timeline = client.get(f"/lots/{lot['id']}/timeline").json()
        assert timeline["total_events"] == 1
        assert timeline["rejected_count"] == 1
        event = timeline["events"][0]
        assert event["outcome"] == "REJECTED"
        assert event["reason"] == "BELOW_STARTING_PRICE"
        assert event["bidder_id"] == "dealer-low"


def test_lock_timeout_rejection_recorded_without_deadlock(
    clean_env: InMemorySpanExporter,
) -> None:
    """Lock timeout returns 503 and records LOCK_TIMEOUT in bid_events without deadlocking."""
    clock = FakeClock(BASE_CLOSE_TIME - timedelta(minutes=5))
    app.dependency_overrides[get_clock] = lambda: clock
    app.dependency_overrides[get_locking_config] = lambda: LockingConfig(lock_timeout_ms=100)

    with TestClient(app) as client:
        lot = _create_lot(client, starting_price=20000)
        lot_id = lot["id"]

        with get_conn() as holder_conn:
            with holder_conn.cursor() as cur:
                cur.execute("SELECT id FROM lots WHERE id = %s FOR UPDATE", (lot_id,))
                cur.fetchone()

                busy_resp = client.post(
                    f"/lots/{lot_id}/bids",
                    json={"bidder_id": "dealer-blocked", "amount": 20500},
                )
                assert busy_resp.status_code == 503
                assert "X-Trace-Id" in busy_resp.headers

            holder_conn.rollback()

        timeline = client.get(f"/lots/{lot_id}/timeline").json()
        assert timeline["total_events"] == 1
        assert timeline["rejected_count"] == 1
        event = timeline["events"][0]
        assert event["outcome"] == "REJECTED"
        assert event["reason"] == "LOCK_TIMEOUT"
        assert event["bidder_id"] == "dealer-blocked"
        assert event["trace_id"] == busy_resp.headers["X-Trace-Id"]


def test_timeline_filters_and_404(clean_env: InMemorySpanExporter) -> None:
    """Timeline supports outcome and bidder_id filters and returns 404 for missing lots."""
    clock = FakeClock(BASE_CLOSE_TIME - timedelta(minutes=5))
    app.dependency_overrides[get_clock] = lambda: clock

    with TestClient(app) as client:
        lot = _create_lot(client, starting_price=10000)
        lot_id = lot["id"]

        assert client.post(
            f"/lots/{lot_id}/bids", json={"bidder_id": "dealer-1", "amount": 10000}
        ).status_code == 201
        assert client.post(
            f"/lots/{lot_id}/bids", json={"bidder_id": "dealer-2", "amount": 10000}
        ).status_code == 400
        assert client.post(
            f"/lots/{lot_id}/bids", json={"bidder_id": "dealer-2", "amount": 10500}
        ).status_code == 201

        rejected_only = client.get(f"/lots/{lot_id}/timeline?outcome=REJECTED").json()
        assert rejected_only["total_events"] == 3
        assert len(rejected_only["events"]) == 1
        assert rejected_only["events"][0]["bidder_id"] == "dealer-2"
        assert rejected_only["events"][0]["outcome"] == "REJECTED"

        dealer2_only = client.get(f"/lots/{lot_id}/timeline?bidder_id=dealer-2").json()
        assert len(dealer2_only["events"]) == 2
        assert [e["outcome"] for e in dealer2_only["events"]] == ["REJECTED", "ACCEPTED"]

        missing = client.get("/lots/999999/timeline")
        assert missing.status_code == 404


def test_otel_spans_and_trace_id_propagation(clean_env: InMemorySpanExporter) -> None:
    """Bid placement emits bid.lock_lot, bid.validate, and bid.commit spans with matching trace_id."""
    clock = FakeClock(BASE_CLOSE_TIME - timedelta(seconds=10))
    app.dependency_overrides[get_clock] = lambda: clock
    app.dependency_overrides[get_auto_extend_config] = lambda: AutoExtendConfig(
        enabled=True, window_seconds=30, extension_seconds=30
    )

    with TestClient(app) as client:
        lot = _create_lot(client, starting_price=12000)
        lot_id = lot["id"]
        clean_env.clear()

        resp = client.post(
            f"/lots/{lot_id}/bids",
            json={"bidder_id": "dealer-otel", "amount": 12500},
        )
        assert resp.status_code == 201
        trace_id = resp.headers["X-Trace-Id"]
        assert len(trace_id) == 32

    spans = clean_env.get_finished_spans()
    span_by_name = {s.name: s for s in spans}
    assert {"bid.lock_lot", "bid.validate", "bid.commit"}.issubset(span_by_name.keys())

    for span_name in ("bid.lock_lot", "bid.validate", "bid.commit"):
        span = span_by_name[span_name]
        assert format(span.context.trace_id, "032x") == trace_id

    assert span_by_name["bid.lock_lot"].attributes["lock.acquired"] is True
    assert span_by_name["bid.validate"].attributes["bid.outcome"] == "ACCEPTED"
    assert span_by_name["bid.commit"].attributes["lot.extended"] is True


def test_support_ui_is_served(clean_env: InMemorySpanExporter) -> None:
    """Static support timeline UI assets are served at /support."""
    with TestClient(app) as client:
        html_resp = client.get("/support/")
        assert html_resp.status_code == 200
        assert "SmartAuction Support" in html_resp.text

        css_resp = client.get("/support/styles.css")
        assert css_resp.status_code == 200

        js_resp = client.get("/support/timeline.js")
        assert js_resp.status_code == 200
