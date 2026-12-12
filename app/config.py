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
