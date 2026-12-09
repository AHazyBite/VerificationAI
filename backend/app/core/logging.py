"""PHI-safe logging.

Rules enforced here:
- Log calls pass record IDs only (see `log_event`).
- Exception messages are never written: they can carry patient values
  (SQL parameters, payer response text). We log the exception class and the
  code location of each frame, nothing else.
"""
from __future__ import annotations

import json
import logging
import re
import sys
import traceback
from datetime import datetime, timezone

_ALLOWED_VALUE_TYPES = (int, float, bool, type(None))


class SafeFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if fields:
            payload.update(fields)
        if record.exc_info:
            payload["exception"] = safe_exception(record.exc_info[1])
        return json.dumps(payload, default=str)


def safe_exception(exc: BaseException | None) -> dict:
    """Exception class plus frame locations. Never the message."""
    if exc is None:
        return {}
    frames = [
        f"{f.filename.rsplit('/', 1)[-1]}:{f.lineno}:{f.name}"
        for f in traceback.extract_tb(exc.__traceback__)
    ]
    return {"type": type(exc).__name__, "frames": frames[-8:]}


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(SafeFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Access logs would include query strings; our own middleware logs paths.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("weasyprint").setLevel(logging.ERROR)
    logging.getLogger("fontTools").setLevel(logging.ERROR)


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **ids) -> None:
    """Log a fixed event name plus record IDs / short codes.

    String values are allowed only if they are short machine codes
    (status names, source names). Anything else is dropped, including
    anything shaped like an identifier or a date.
    """
    fields = {}
    for key, value in ids.items():
        if isinstance(value, _ALLOWED_VALUE_TYPES):
            fields[key] = value
        elif isinstance(value, str) and len(value) <= 40 and _is_code(value):
            fields[key] = value
        else:
            fields[key] = "[omitted]"
    logger.log(level, event, extra={"fields": fields})


def _is_code(value: str) -> bool:
    """Short machine codes only. A run of four or more digits is refused:
    that is what member IDs, subscriber IDs and dates of birth look like."""
    if not all(ch.isalnum() or ch in "_-.:/{}" for ch in value):
        return False
    return re.search(r"\d{4,}", value) is None
