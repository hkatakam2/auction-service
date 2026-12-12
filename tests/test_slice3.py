from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.testclient import TestClient
import pytest
import redis
from redis.exceptions import RedisError

from app.cache import RedisBidHistoryCache, get_bid_history_cache
from app.config import CacheConfig, get_cache_config
from app.db import get_conn, init_db
from app.main import app


@pytest.fixture
def clean_state() -> Iterator[None]:
    """Initialize schema, truncate tables, flush Redis, and clear overrides."""
    init_db()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE bids, lots RESTART IDENTITY CASCADE")
        conn.commit()
    redis_client = redis.Redis.from_url(get_cache_config().redis_url, decode_responses=True)
    redis_client.flushdb()
    try:
        yield
    finally:
        app.dependency_overrides.clear()
        redis_client.flushdb()


def _future_close_time(minutes: int = 10) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def _create_lot(client: TestClient, starting_price: int = 10000) -> dict[str, Any]:
    resp = client.post(
        "/lots",
        json={
            "title": "2023 Porsche 911 GT3",
            "starting_price": starting_price,
            "close_time": _future_close_time(),
        },
    )
    assert resp.status_code == 201
    return resp.json()


def test_paginated_bid_history_ordering_and_pagination(clean_state: None) -> None:
    """Bid history returns newest-first pages with accurate total and has_next."""
    with TestClient(app) as client:
        lot = _create_lot(client)
        lot_id = lot["id"]

        for i in range(5):
            bid_resp = client.post(
                f"/lots/{lot_id}/bids",
                json={"bidder_id": f"dealer-{i + 1}", "amount": 10000 + i * 100},
            )
            assert bid_resp.status_code == 201

        page1 = client.get(f"/lots/{lot_id}/bids?page=1&page_size=2")
        assert page1.status_code == 200
        body1 = page1.json()
        assert body1["total"] == 5
        assert body1["has_next"] is True
        assert [b["amount"] for b in body1["items"]] == [10400, 10300]

        page2 = client.get(f"/lots/{lot_id}/bids?page=2&page_size=2")
        assert page2.status_code == 200
        body2 = page2.json()
        assert body2["has_next"] is True
        assert [b["amount"] for b in body2["items"]] == [10200, 10100]

        page3 = client.get(f"/lots/{lot_id}/bids?page=3&page_size=2")
        assert page3.status_code == 200
        body3 = page3.json()
        assert body3["has_next"] is False
        assert [b["amount"] for b in body3["items"]] == [10000]

        missing = client.get("/lots/999999/bids")
        assert missing.status_code == 404


def test_bid_history_cache_hit_and_post_commit_invalidation(clean_state: None) -> None:
    """History endpoint caches pages in Redis and invalidates after a committed bid."""
    with TestClient(app) as client:
        lot = _create_lot(client)
        lot_id = lot["id"]

        r1 = client.post(
            f"/lots/{lot_id}/bids",
            json={"bidder_id": "dealer-1", "amount": 10000},
        )
        assert r1.status_code == 201

        miss_resp = client.get(f"/lots/{lot_id}/bids?page=1&page_size=10")
        assert miss_resp.status_code == 200
        assert miss_resp.headers["X-Cache"] == "MISS"
        assert [b["amount"] for b in miss_resp.json()["items"]] == [10000]

        hit_resp = client.get(f"/lots/{lot_id}/bids?page=1&page_size=10")
        assert hit_resp.status_code == 200
        assert hit_resp.headers["X-Cache"] == "HIT"
        assert [b["amount"] for b in hit_resp.json()["items"]] == [10000]

        r2 = client.post(
            f"/lots/{lot_id}/bids",
            json={"bidder_id": "dealer-2", "amount": 10500},
        )
        assert r2.status_code == 201

        after_bid = client.get(f"/lots/{lot_id}/bids?page=1&page_size=10")
        assert after_bid.status_code == 200
        assert after_bid.headers["X-Cache"] == "MISS"
        assert [b["amount"] for b in after_bid.json()["items"]] == [10500, 10000]

        hit_again = client.get(f"/lots/{lot_id}/bids?page=1&page_size=10")
        assert hit_again.status_code == 200
        assert hit_again.headers["X-Cache"] == "HIT"


def test_rejected_bid_does_not_invalidate_cache(clean_state: None) -> None:
    """A rejected 400 bid must not invalidate cached bid history."""
    with TestClient(app) as client:
        lot = _create_lot(client)
        lot_id = lot["id"]

        assert (
            client.post(
                f"/lots/{lot_id}/bids",
                json={"bidder_id": "dealer-1", "amount": 10500},
            ).status_code
            == 201
        )
        warm = client.get(f"/lots/{lot_id}/bids?page=1&page_size=10")
        assert warm.headers["X-Cache"] == "MISS"

        rejected = client.post(
            f"/lots/{lot_id}/bids",
            json={"bidder_id": "dealer-2", "amount": 10000},
        )
        assert rejected.status_code == 400

        still_cached = client.get(f"/lots/{lot_id}/bids?page=1&page_size=10")
        assert still_cached.status_code == 200
        assert still_cached.headers["X-Cache"] == "HIT"


def test_invalidation_runs_strictly_after_commit(clean_state: None) -> None:
    """Cache invalidation must only run after the new bid is committed in Postgres."""
    observed_amounts_at_invalidation: list[list[int]] = []

    class SpyCache:
        def get_page(self, lot_id: int, page: int, page_size: int) -> dict[str, Any] | None:
            return None

        def set_page(
            self,
            lot_id: int,
            page: int,
            page_size: int,
            payload: dict[str, Any],
            ttl_seconds: int,
        ) -> None:
            pass

        def invalidate_lot(self, lot_id: int) -> None:
            with get_conn() as fresh_conn:
                with fresh_conn.cursor() as cur:
                    cur.execute(
                        "SELECT amount FROM bids WHERE lot_id = %s ORDER BY id ASC",
                        (lot_id,),
                    )
                    observed_amounts_at_invalidation.append(
                        [row["amount"] for row in cur.fetchall()]
                    )

    app.dependency_overrides[get_bid_history_cache] = lambda: SpyCache()

    with TestClient(app) as client:
        lot = _create_lot(client)
        resp = client.post(
            f"/lots/{lot['id']}/bids",
            json={"bidder_id": "dealer-1", "amount": 11000},
        )
        assert resp.status_code == 201

    assert observed_amounts_at_invalidation == [[11000]]


def test_cache_disabled_bypasses_redis(clean_state: None) -> None:
    """When BID_HISTORY_CACHE_ENABLED is false, reads bypass Redis with X-Cache: BYPASS."""
    app.dependency_overrides[get_cache_config] = lambda: CacheConfig(enabled=False)

    with TestClient(app) as client:
        lot = _create_lot(client)
        lot_id = lot["id"]
        assert (
            client.post(
                f"/lots/{lot_id}/bids",
                json={"bidder_id": "dealer-1", "amount": 10000},
            ).status_code
            == 201
        )

        r1 = client.get(f"/lots/{lot_id}/bids")
        r2 = client.get(f"/lots/{lot_id}/bids")
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r1.headers["X-Cache"] == "BYPASS"
        assert r2.headers["X-Cache"] == "BYPASS"


def test_redis_outage_degrades_gracefully(clean_state: None) -> None:
    """Redis errors fall back to Postgres on reads and do not fail committed bids."""

    class BrokenRedisClient:
        def get(self, key: str) -> None:
            raise RedisError("redis connection refused")

        def set(self, key: str, value: str, ex: int | None = None) -> None:
            raise RedisError("redis connection refused")

        def incr(self, key: str) -> None:
            raise RedisError("redis connection refused")

    broken_cache = RedisBidHistoryCache(BrokenRedisClient())  # type: ignore[arg-type]
    app.dependency_overrides[get_bid_history_cache] = lambda: broken_cache

    with TestClient(app) as client:
        lot = _create_lot(client)
        lot_id = lot["id"]

        bid_resp = client.post(
            f"/lots/{lot_id}/bids",
            json={"bidder_id": "dealer-1", "amount": 10500},
        )
        assert bid_resp.status_code == 201

        history_resp = client.get(f"/lots/{lot_id}/bids")
        assert history_resp.status_code == 200
        assert history_resp.headers["X-Cache"] == "MISS"
        assert [b["amount"] for b in history_resp.json()["items"]] == [10500]


def test_live_price_summary_column_stays_strongly_consistent(clean_state: None) -> None:
    """GET /lots/{id} serves exact current_price and highest_bidder_id immediately."""
    with TestClient(app) as client:
        lot = _create_lot(client, starting_price=15000)
        lot_id = lot["id"]

        assert (
            client.post(
                f"/lots/{lot_id}/bids",
                json={"bidder_id": "dealer-1", "amount": 15000},
            ).status_code
            == 201
        )
        lot_after_1 = client.get(f"/lots/{lot_id}").json()
        assert lot_after_1["current_price"] == 15000
        assert lot_after_1["highest_bidder_id"] == "dealer-1"

        assert (
            client.post(
                f"/lots/{lot_id}/bids",
                json={"bidder_id": "dealer-2", "amount": 15750},
            ).status_code
            == 201
        )
        lot_after_2 = client.get(f"/lots/{lot_id}").json()
        assert lot_after_2["current_price"] == 15750
        assert lot_after_2["highest_bidder_id"] == "dealer-2"
