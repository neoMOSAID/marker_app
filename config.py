
"""User configuration persistence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional


CONFIG_FILE = Path.home() / ".marker_config.json"


def load_config() -> dict:
    """Load saved configuration, return empty dict if not found."""
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_config(config: dict) -> None:
    """Save configuration to disk."""
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_FILE)


def get_config_value(key: str, default: Optional[str] = None) -> Optional[str]:
    """Get a config value by key."""
    return load_config().get(key, default)


def set_config_value(key: str, value: str) -> None:
    """Set a single config value."""
    cfg = load_config()
    cfg[key] = value
    save_config(cfg)
    