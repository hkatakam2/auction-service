from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading

from fastapi.testclient import TestClient
import pytest

from app.config import LockingConfig, get_locking_config
from app.db import get_conn, init_db
from app.main import app


@pytest.fixture
def clean_db() -> Iterator[None]:
    """Initialize schema, truncate tables, and clear dependency overrides."""
    init_db()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE bids, lots RESTART IDENTITY CASCADE")
        conn.commit()
    try:
        yield
    finally:
        app.dependency_overrides.clear()


def _future_close_time(minutes: int = 10) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def test_concurrent_50_bids_serialize_cleanly(clean_db: None) -> None:
    """50 concurrent bids on one lot serialize cleanly with strictly increasing amounts."""
    with TestClient(app) as setup_client:
        create_resp = setup_client.post(
            "/lots",
            json={
                "title": "2023 Porsche 911 GT3",
                "starting_price": 10000,
                "close_time": _future_close_time(),
            },
        )
        assert create_resp.status_code == 201
        lot_id = create_resp.json()["id"]

    num_bidders = 50
    barrier = threading.Barrier(num_bidders)

    def _submit_bid(i: int) -> int:
        # Each thread uses its own TestClient without re-running lifespan.
        client = TestClient(app)
        barrier.wait()
        resp = client.post(
            f"/lots/{lot_id}/bids",
            json={"bidder_id": f"dealer-{i}", "amount": 10000 + i * 100},
        )
        return resp.status_code

    with ThreadPoolExecutor(max_workers=num_bidders) as pool:
        statuses = list(pool.map(_submit_bid, range(1, num_bidders + 1)))

    assert all(code in (201, 400) for code in statuses)
    assert any(code == 201 for code in statuses)

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, bidder_id, amount FROM bids WHERE lot_id = %s ORDER BY id ASC",
                (lot_id,),
            )
            bids = cur.fetchall()
            cur.execute(
                "SELECT current_price, highest_bidder_id FROM lots WHERE id = %s",
                (lot_id,),
            )
            lot = cur.fetchone()

    amounts = [b["amount"] for b in bids]
    assert len(amounts) >= 1
    assert amounts == sorted(amounts)
    assert len(set(amounts)) == len(amounts)
    assert lot["current_price"] == 15000
    assert lot["highest_bidder_id"] == "dealer-50"
    assert bids[-1]["amount"] == lot["current_price"]
    assert bids[-1]["bidder_id"] == lot["highest_bidder_id"]


def test_lock_timeout_returns_503_when_row_is_locked(clean_db: None) -> None:
    """A bid waiting past lock_timeout fails fast with 503 and Retry-After."""
    app.dependency_overrides[get_locking_config] = lambda: LockingConfig(
        lock_timeout_ms=100
    )

    with TestClient(app) as client:
        lot = client.post(
            "/lots",
            json={
                "title": "2022 BMW M3",
                "starting_price": 20000,
                "close_time": _future_close_time(),
            },
        ).json()

        with get_conn() as holder_conn:
            with holder_conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM lots WHERE id = %s FOR UPDATE",
                    (lot["id"],),
                )
                cur.fetchone()

                busy_resp = client.post(
                    f"/lots/{lot['id']}/bids",
                    json={"bidder_id": "dealer-1", "amount": 20500},
                )
                assert busy_resp.status_code == 503
                assert "Retry-After" in busy_resp.headers

            holder_conn.rollback()

        ok_resp = client.post(
            f"/lots/{lot['id']}/bids",
            json={"bidder_id": "dealer-1", "amount": 20500},
        )
        assert ok_resp.status_code == 201


def test_row_lock_does_not_block_other_lots(clean_db: None) -> None:
    """Row-level locking on Lot A must not block bids on Lot B."""
    with TestClient(app) as client:
        lot_a = client.post(
            "/lots",
            json={
                "title": "Lot A",
                "starting_price": 10000,
                "close_time": _future_close_time(),
            },
        ).json()
        lot_b = client.post(
            "/lots",
            json={
                "title": "Lot B",
                "starting_price": 10000,
                "close_time": _future_close_time(),
            },
        ).json()

        with get_conn() as holder_conn:
            with holder_conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM lots WHERE id = %s FOR UPDATE",
                    (lot_a["id"],),
                )
                cur.fetchone()

                resp_b = client.post(
                    f"/lots/{lot_b['id']}/bids",
                    json={"bidder_id": "dealer-2", "amount": 10500},
                )
                assert resp_b.status_code == 201
                assert resp_b.json()["amount"] == 10500

            holder_conn.rollback()
