import json
import logging
from typing import Any, Protocol

from fastapi import Depends
import redis
from redis.exceptions import RedisError

from app.config import CacheConfig, get_cache_config

logger = logging.getLogger(__name__)

_REDIS_CLIENTS: dict[str, redis.Redis] = {}


def _get_redis_client(redis_url: str) -> redis.Redis:
    """Return a cached Redis client for the given URL."""
    client = _REDIS_CLIENTS.get(redis_url)
    if client is None:
        client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
        )
        _REDIS_CLIENTS[redis_url] = client
    return client


class BidHistoryCache(Protocol):
    """Protocol for paginated bid history caching and lot invalidation."""

    def get_page(self, lot_id: int, page: int, page_size: int) -> dict[str, Any] | None:
        """Return a cached bid history page or None on miss/error."""
        ...

    def set_page(
        self,
        lot_id: int,
        page: int,
        page_size: int,
        payload: dict[str, Any],
        ttl_seconds: int,
    ) -> None:
        """Store a bid history page in the cache."""
        ...

    def invalidate_lot(self, lot_id: int) -> None:
        """Invalidate all cached bid history pages for a lot."""
        ...


class RedisBidHistoryCache:
    """Versioned-key Redis cache for paginated bid history."""

    def __init__(self, client: redis.Redis) -> None:
        self._client = client

    @staticmethod
    def _version_key(lot_id: int) -> str:
        return f"lot:{lot_id}:bids:ver"

    @staticmethod
    def _page_key(lot_id: int, version: str, page: int, page_size: int) -> str:
        return f"lot:{lot_id}:bids:v{version}:p{page}:s{page_size}"

    def _read_version(self, lot_id: int) -> str:
        version = self._client.get(self._version_key(lot_id))
        return version if version is not None else "0"

    def get_page(self, lot_id: int, page: int, page_size: int) -> dict[str, Any] | None:
        """Return a cached bid history page or None on miss or Redis outage."""
        try:
            version = self._read_version(lot_id)
            raw = self._client.get(self._page_key(lot_id, version, page, page_size))
        except RedisError as exc:
            logger.warning("Redis get_page failed for lot %s: %s", lot_id, exc)
            return None
        if raw is None:
            return None
        return json.loads(raw)

    def set_page(
        self,
        lot_id: int,
        page: int,
        page_size: int,
        payload: dict[str, Any],
        ttl_seconds: int,
    ) -> None:
        """Store a bid history page in Redis with a TTL."""
        try:
            version = self._read_version(lot_id)
            key = self._page_key(lot_id, version, page, page_size)
            self._client.set(key, json.dumps(payload), ex=ttl_seconds)
        except RedisError as exc:
            logger.warning("Redis set_page failed for lot %s: %s", lot_id, exc)

    def invalidate_lot(self, lot_id: int) -> None:
        """Atomically bump the lot's cache version in O(1) to invalidate all pages."""
        try:
            self._client.incr(self._version_key(lot_id))
        except RedisError as exc:
            logger.warning("Redis invalidate_lot failed for lot %s: %s", lot_id, exc)


def get_bid_history_cache(
    cache_config: CacheConfig = Depends(get_cache_config),
) -> BidHistoryCache:
    """FastAPI dependency returning a Redis-backed BidHistoryCache."""
    return RedisBidHistoryCache(_get_redis_client(cache_config.redis_url))
