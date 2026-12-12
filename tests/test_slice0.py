from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
import pytest

from app.db import get_conn, init_db
from app.main import app


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Initialize schema, truncate tables before each test, and yield TestClient."""
    init_db()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE bids, lots RESTART IDENTITY CASCADE")
        conn.commit()
    with TestClient(app) as test_client:
        yield test_client


def _future_close_time(minutes: int = 10) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def _past_close_time(minutes: int = 10) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def test_create_and_get_lot(client: TestClient) -> None:
    create_resp = client.post(
        "/lots",
        json={
            "title": "2022 Honda Accord EX-L",
            "starting_price": 15000,
            "close_time": _future_close_time(),
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["title"] == "2022 Honda Accord EX-L"
    assert created["starting_price"] == 15000
    assert created["current_price"] == 15000
    assert created["highest_bidder_id"] is None

    get_resp = client.get(f"/lots/{created['id']}")
    assert get_resp.status_code == 200
    assert get_resp.json() == created


def test_get_nonexistent_lot_returns_404(client: TestClient) -> None:
    resp = client.get("/lots/99999")
    assert resp.status_code == 404


def test_place_valid_bids_updates_lot(client: TestClient) -> None:
    lot = client.post(
        "/lots",
        json={
            "title": "2021 Toyota Camry SE",
            "starting_price": 18000,
            "close_time": _future_close_time(),
        },
    ).json()

    first_bid = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 18000},
    )
    assert first_bid.status_code == 201
    assert first_bid.json()["amount"] == 18000

    lot_after_first = client.get(f"/lots/{lot['id']}").json()
    assert lot_after_first["current_price"] == 18000
    assert lot_after_first["highest_bidder_id"] == "dealer-1"

    second_bid = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-2", "amount": 18500},
    )
    assert second_bid.status_code == 201
    assert second_bid.json()["bidder_id"] == "dealer-2"

    lot_after_second = client.get(f"/lots/{lot['id']}").json()
    assert lot_after_second["current_price"] == 18500
    assert lot_after_second["highest_bidder_id"] == "dealer-2"


def test_bid_too_low_rejected(client: TestClient) -> None:
    lot = client.post(
        "/lots",
        json={
            "title": "2020 Ford F-150 XLT",
            "starting_price": 25000,
            "close_time": _future_close_time(),
        },
    ).json()

    low_first = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 24999},
    )
    assert low_first.status_code == 400

    valid_first = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 25000},
    )
    assert valid_first.status_code == 201

    equal_second = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-2", "amount": 25000},
    )
    assert equal_second.status_code == 400

    lower_second = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-2", "amount": 24000},
    )
    assert lower_second.status_code == 400


def test_bid_on_closed_lot_rejected(client: TestClient) -> None:
    lot = client.post(
        "/lots",
        json={
            "title": "2019 Chevrolet Malibu",
            "starting_price": 12000,
            "close_time": _past_close_time(),
        },
    ).json()

    resp = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 12500},
    )
    assert resp.status_code == 400


def test_bid_on_nonexistent_lot_returns_404(client: TestClient) -> None:
    resp = client.post(
        "/lots/99999/bids",
        json={"bidder_id": "dealer-1", "amount": 15000},
    )
    assert resp.status_code == 404
