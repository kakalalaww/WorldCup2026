"""
Workspace configuration helpers.

Keeps runtime defaults aligned with `data/settings.json` so CLI entrypoints,
backtests, and future automation do not silently drift away from the workspace
budget and profile assumptions.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def load_workspace_settings(workspace_root: Optional[str] = None) -> Dict[str, Any]:
    """Load workspace settings from `data/settings.json` if present."""
    root = workspace_root or os.getcwd()
    path = os.path.join(root, "data", "settings.json")
    return _read_json(path) or {}


def workspace_default_capital(
    workspace_root: Optional[str] = None,
    fallback: float = 1000.0,
) -> float:
    """
    Resolve the workspace default bankroll / budget.

    Precedence inside `data/settings.json`:
      1. total_budget
      2. initial_capital
      3. capital
      4. fallback
    """
    settings = load_workspace_settings(workspace_root)
    for key in ("total_budget", "initial_capital", "capital"):
        value = settings.get(key)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return float(fallback)
