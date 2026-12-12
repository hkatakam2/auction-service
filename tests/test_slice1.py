from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
import pytest

from app.clock import FakeClock, get_clock
from app.config import AutoExtendConfig, get_auto_extend_config
from app.db import get_conn, init_db
import app.main as main_module
from app.main import app


BASE_CLOSE_TIME = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def fake_clock() -> FakeClock:
    """Provide a deterministic FakeClock starting 45 seconds before BASE_CLOSE_TIME."""
    return FakeClock(BASE_CLOSE_TIME - timedelta(seconds=45))


@pytest.fixture
def client_factory(
    fake_clock: FakeClock,
) -> Iterator[Callable[[AutoExtendConfig | None], TestClient]]:
    """Yield a TestClient factory with clean DB state and dependency overrides."""
    init_db()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE bids, lots RESTART IDENTITY CASCADE")
        conn.commit()

    clients: list[TestClient] = []

    def _make_client(
        config: AutoExtendConfig | None = None,
        *,
        raise_server_exceptions: bool = True,
    ) -> TestClient:
        effective_config = config or AutoExtendConfig(
            enabled=True,
            window_seconds=30,
            extension_seconds=30,
        )
        app.dependency_overrides[get_clock] = lambda: fake_clock
        app.dependency_overrides[get_auto_extend_config] = lambda: effective_config
        client = TestClient(app, raise_server_exceptions=raise_server_exceptions)
        client.__enter__()
        clients.append(client)
        return client

    try:
        yield _make_client
    finally:
        for client in clients:
            client.__exit__(None, None, None)
        app.dependency_overrides.clear()


def _create_lot(client: TestClient, close_time: datetime = BASE_CLOSE_TIME) -> dict:
    resp = client.post(
        "/lots",
        json={
            "title": "2023 BMW 330i",
            "starting_price": 20000,
            "close_time": close_time.isoformat(),
        },
    )
    assert resp.status_code == 201
    return resp.json()


def test_bid_outside_extension_window_does_not_extend(
    fake_clock: FakeClock,
    client_factory: Callable[..., TestClient],
) -> None:
    client = client_factory()
    lot = _create_lot(client)

    # fake_clock is at 11:59:15 (45s before 12:00:00, outside 30s window)
    resp = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 20000},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["extended"] is False
    assert datetime.fromisoformat(data["close_time"]) == BASE_CLOSE_TIME

    lot_after = client.get(f"/lots/{lot['id']}").json()
    assert datetime.fromisoformat(lot_after["close_time"]) == BASE_CLOSE_TIME
    assert lot_after["extension_count"] == 0


def test_bid_inside_extension_window_extends_close_time(
    fake_clock: FakeClock,
    client_factory: Callable[..., TestClient],
) -> None:
    client = client_factory()
    lot = _create_lot(client)

    fake_clock.set(BASE_CLOSE_TIME - timedelta(seconds=10))  # 11:59:50
    resp = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 20500},
    )
    assert resp.status_code == 201
    data = resp.json()
    expected_close = BASE_CLOSE_TIME + timedelta(seconds=20)  # 12:00:20
    assert data["extended"] is True
    assert datetime.fromisoformat(data["close_time"]) == expected_close

    lot_after = client.get(f"/lots/{lot['id']}").json()
    assert datetime.fromisoformat(lot_after["close_time"]) == expected_close
    assert lot_after["extension_count"] == 1


def test_sequential_popcorn_extensions_then_close(
    fake_clock: FakeClock,
    client_factory: Callable[..., TestClient],
) -> None:
    client = client_factory()
    lot = _create_lot(client)

    # Bid 1 at 11:59:50 -> extends to 12:00:20
    fake_clock.set(BASE_CLOSE_TIME - timedelta(seconds=10))
    b1 = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 20000},
    )
    assert b1.status_code == 201
    assert b1.json()["extended"] is True
    assert datetime.fromisoformat(b1.json()["close_time"]) == BASE_CLOSE_TIME + timedelta(seconds=20)

    # Bid 2 at 12:00:15 -> extends to 12:00:45
    fake_clock.set(BASE_CLOSE_TIME + timedelta(seconds=15))
    b2 = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-2", "amount": 20500},
    )
    assert b2.status_code == 201
    assert b2.json()["extended"] is True
    expected_second_close = BASE_CLOSE_TIME + timedelta(seconds=45)
    assert datetime.fromisoformat(b2.json()["close_time"]) == expected_second_close

    lot_after = client.get(f"/lots/{lot['id']}").json()
    assert lot_after["extension_count"] == 2
    assert datetime.fromisoformat(lot_after["close_time"]) == expected_second_close

    # Advance to exact new close_time (12:00:45) -> bid rejected
    fake_clock.set(expected_second_close)
    b3 = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-3", "amount": 21000},
    )
    assert b3.status_code == 400


def test_bid_at_exact_close_time_rejected(
    fake_clock: FakeClock,
    client_factory: Callable[..., TestClient],
) -> None:
    client = client_factory()
    lot = _create_lot(client)

    fake_clock.set(BASE_CLOSE_TIME)
    resp = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 20000},
    )
    assert resp.status_code == 400

    lot_after = client.get(f"/lots/{lot['id']}").json()
    assert datetime.fromisoformat(lot_after["close_time"]) == BASE_CLOSE_TIME
    assert lot_after["extension_count"] == 0


def test_rejected_bids_inside_window_never_extend_clock(
    fake_clock: FakeClock,
    client_factory: Callable[..., TestClient],
) -> None:
    client = client_factory()
    lot = _create_lot(client)

    # First valid bid outside window sets current_price=20000
    b1 = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 20000},
    )
    assert b1.status_code == 201

    # Inside last 10s, tie bid and lower bid are both rejected and must not extend
    fake_clock.set(BASE_CLOSE_TIME - timedelta(seconds=10))
    tie_resp = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-2", "amount": 20000},
    )
    assert tie_resp.status_code == 400

    low_resp = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-2", "amount": 19500},
    )
    assert low_resp.status_code == 400

    lot_after = client.get(f"/lots/{lot['id']}").json()
    assert datetime.fromisoformat(lot_after["close_time"]) == BASE_CLOSE_TIME
    assert lot_after["extension_count"] == 0


def test_feature_flag_disabled_skips_extension(
    fake_clock: FakeClock,
    client_factory: Callable[..., TestClient],
) -> None:
    client = client_factory(
        AutoExtendConfig(enabled=False, window_seconds=30, extension_seconds=30)
    )
    lot = _create_lot(client)

    fake_clock.set(BASE_CLOSE_TIME - timedelta(seconds=10))
    resp = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 20500},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["extended"] is False
    assert datetime.fromisoformat(data["close_time"]) == BASE_CLOSE_TIME

    lot_after = client.get(f"/lots/{lot['id']}").json()
    assert datetime.fromisoformat(lot_after["close_time"]) == BASE_CLOSE_TIME
    assert lot_after["extension_count"] == 0

    fake_clock.set(BASE_CLOSE_TIME)
    closed_resp = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-2", "amount": 21000},
    )
    assert closed_resp.status_code == 400


def test_bid_and_extension_are_atomic_on_db_failure(
    fake_clock: FakeClock,
    client_factory: Callable[..., TestClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_factory(raise_server_exceptions=False)
    lot = _create_lot(client)

    real_get_conn = main_module.get_conn

    class FailingUpdateCursor:
        def __init__(self, inner: object) -> None:
            self._inner = inner

        def execute(self, query: str, params: object = None) -> object:
            if "UPDATE lots" in query:
                raise RuntimeError("simulated db failure")
            return self._inner.execute(query, params)

        def fetchone(self) -> object:
            return self._inner.fetchone()

        def __enter__(self) -> "FailingUpdateCursor":
            self._inner.__enter__()
            return self

        def __exit__(self, exc_type: object, exc: object, tb: object) -> object:
            return self._inner.__exit__(exc_type, exc, tb)

    class FailingUpdateConn:
        def __init__(self, inner: object) -> None:
            self._inner = inner

        def cursor(self) -> FailingUpdateCursor:
            return FailingUpdateCursor(self._inner.cursor())

        def commit(self) -> None:
            self._inner.commit()

    @contextmanager
    def failing_get_conn() -> Iterator[FailingUpdateConn]:
        with real_get_conn() as conn:
            yield FailingUpdateConn(conn)

    fake_clock.set(BASE_CLOSE_TIME - timedelta(seconds=10))
    monkeypatch.setattr(main_module, "get_conn", failing_get_conn)

    resp = client.post(
        f"/lots/{lot['id']}/bids",
        json={"bidder_id": "dealer-1", "amount": 20500},
    )
    assert resp.status_code == 500

    # Verify PostgreSQL rolled back the INSERT INTO bids as well as the UPDATE lots
    with real_get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM bids WHERE lot_id = %s", (lot["id"],))
            bid_count = cur.fetchone()["cnt"]
    assert bid_count == 0

    lot_after = client.get(f"/lots/{lot['id']}").json()
    assert datetime.fromisoformat(lot_after["close_time"]) == BASE_CLOSE_TIME
    assert lot_after["extension_count"] == 0
    assert lot_after["current_price"] == 20000
    assert lot_after["highest_bidder_id"] is None
