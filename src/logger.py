"""
Structured logging for the World Cup 2026 betting system.

Replaces scattered print() calls with configurable log levels, file output,
and structured context.  All existing modules can be migrated incrementally:
  from logger import log
  log.info("Bet placed", match=match, stake=stake)
"""

from __future__ import annotations

import os
import sys
import json
import logging
import logging.handlers
from datetime import datetime
from typing import Any, Dict, Optional

# ---------------------------------------------------------------------------
# Formatter
# ---------------------------------------------------------------------------

class StructuredFormatter(logging.Formatter):
    """JSON-structured log lines for machine readability + plain text fallback."""

    def __init__(self, fmt_plain: str = None, use_json: bool = False):
        super().__init__()
        self.use_json = use_json
        self._plain_fmt = fmt_plain or "%(asctime)s [%(levelname)-5s] %(name)s: %(message)s"
        self._plain_formatter = logging.Formatter(self._plain_fmt, datefmt="%Y-%m-%dT%H:%M:%S")

    def format(self, record: logging.LogRecord) -> str:
        if self.use_json:
            return self._format_json(record)
        return self._plain_formatter.format(record)

    def _format_json(self, record: logging.LogRecord) -> str:
        obj: Dict[str, Any] = {
            "ts": datetime.utcfromtimestamp(record.created).isoformat() + "Z",
            "lvl": record.levelname,
            "name": record.name,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            obj["ctx"] = extra
        if record.exc_info and record.exc_info[1]:
            obj["exc"] = str(record.exc_info[1])
        return json.dumps(obj, ensure_ascii=False, default=str)


# ---------------------------------------------------------------------------
# Logger factory
# ---------------------------------------------------------------------------

_loggers: Dict[str, logging.Logger] = {}
_log_initialized = False


def init_logging(
    level: int = logging.INFO,
    log_file: Optional[str] = None,
    use_json: bool = False,
    console: bool = True,
) -> None:
    """Initialize the logging system. Call once at startup."""
    global _log_initialized
    if _log_initialized:
        return

    root = logging.getLogger("worldcup")
    root.setLevel(level)

    # Console handler
    if console:
        ch = logging.StreamHandler(sys.stderr)
        ch.setLevel(level)
        ch.setFormatter(StructuredFormatter(use_json=False))
        root.addHandler(ch)

    # File handler with rotation
    if log_file:
        os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        fh.setLevel(level)
        fh.setFormatter(StructuredFormatter(use_json=use_json))
        root.addHandler(fh)

    _log_initialized = True


def get_logger(name: str = "worldcup") -> logging.Logger:
    """Get a logger for the given module name."""
    if name not in _loggers:
        _loggers[name] = logging.getLogger(name)
    return _loggers[name]


class LogAdapter:
    """Adapter that supports .info(msg, **extra_fields) style calls."""

    def __init__(self, logger: logging.Logger):
        self._logger = logger

    def _log(self, level: int, msg: str, **kwargs):
        if not self._logger.isEnabledFor(level):
            return
        record = self._logger.makeRecord(
            self._logger.name, level, "", 0, msg, (), None
        )
        if kwargs:
            record.extra_fields = kwargs  # type: ignore[attr-defined]
        self._logger.handle(record)

    def debug(self, msg: str, **kwargs):
        self._log(logging.DEBUG, msg, **kwargs)

    def info(self, msg: str, **kwargs):
        self._log(logging.INFO, msg, **kwargs)

    def warning(self, msg: str, **kwargs):
        self._log(logging.WARNING, msg, **kwargs)

    def error(self, msg: str, **kwargs):
        self._log(logging.ERROR, msg, **kwargs)

    def exception(self, msg: str, **kwargs):
        self._logger.exception(msg)


# ---------------------------------------------------------------------------
# Module-level convenience
# ---------------------------------------------------------------------------

class _ModuleProxy:
    """Lazy logger that auto-initializes on first use."""

    def __getattr__(self, name: str):
        if not _log_initialized:
            init_logging()
        return getattr(LogAdapter(get_logger("worldcup")), name)


log = _ModuleProxy()
