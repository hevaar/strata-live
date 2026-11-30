from __future__ import annotations
import os
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.getenv("STRATA_CONFIG", ROOT / "config.yaml"))


def load_config() -> dict:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg.setdefault("app", {})
    cfg["app"]["poll_interval_seconds"] = int(os.getenv("POLL_INTERVAL_SECONDS", cfg["app"].get("poll_interval_seconds", 900)))
    cfg["app"]["acled_interval_seconds"] = int(os.getenv("ACLED_INTERVAL_SECONDS", cfg["app"].get("acled_interval_seconds", 14400)))
    cfg["app"]["firms_interval_seconds"] = int(os.getenv("FIRMS_INTERVAL_SECONDS", cfg["app"].get("firms_interval_seconds", 3600)))
    return cfg


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
