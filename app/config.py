from dataclasses import dataclass
import os

_TRUTHY_VALUES = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class AutoExtendConfig:
    """Feature-flag and timing configuration for popcorn auto-extend."""

    enabled: bool = True
    window_seconds: int = 30
    extension_seconds: int = 30


def get_auto_extend_config() -> AutoExtendConfig:
    """FastAPI dependency reading auto-extend configuration from env vars."""
    enabled_raw = os.getenv("AUTO_EXTEND_ENABLED", "true").strip().lower()
    window_seconds = int(os.getenv("AUTO_EXTEND_WINDOW_SECONDS", "30"))
    extension_seconds = int(os.getenv("AUTO_EXTEND_DURATION_SECONDS", "30"))
    return AutoExtendConfig(
        enabled=enabled_raw in _TRUTHY_VALUES,
        window_seconds=window_seconds,
        extension_seconds=extension_seconds,
    )


@dataclass(frozen=True)
class LockingConfig:
    """Configuration for bounded row-level locking during bid placement."""

    lock_timeout_ms: int = 2000


def get_locking_config() -> LockingConfig:
    """FastAPI dependency reading bid lock timeout configuration from env vars."""
    raw = os.getenv("BID_LOCK_TIMEOUT_MS", "2000").strip()
    lock_timeout_ms = int(raw)
    if lock_timeout_ms <= 0:
        raise ValueError("BID_LOCK_TIMEOUT_MS must be a positive integer")
    return LockingConfig(lock_timeout_ms=lock_timeout_ms)


@dataclass(frozen=True)
class CacheConfig:
    """Configuration for Redis-backed paginated bid history caching."""

    enabled: bool = True
    ttl_seconds: int = 30
    redis_url: str = "redis://localhost:6379/0"


def get_cache_config() -> CacheConfig:
    """FastAPI dependency reading bid history cache configuration from env vars."""
    enabled_raw = os.getenv("BID_HISTORY_CACHE_ENABLED", "true").strip().lower()
    ttl_seconds = int(os.getenv("BID_HISTORY_CACHE_TTL_SECONDS", "30").strip())
    if ttl_seconds <= 0:
        raise ValueError("BID_HISTORY_CACHE_TTL_SECONDS must be a positive integer")
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0").strip()
    return CacheConfig(
        enabled=enabled_raw in _TRUTHY_VALUES,
        ttl_seconds=ttl_seconds,
        redis_url=redis_url,
    )
