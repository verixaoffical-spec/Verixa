"""Hardening 29: with LOG_FORMAT=json every log line is one JSON object on stdout (time, level, logger, message, plus
the request fields of an access line and the traceback of an error), so a log service can filter on them. Without it the
logs stay plain text for a developer's console."""
import json
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any

ACCESS = ("client", "method", "path", "http", "status")  # uvicorn.access passes these as the record's args


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {"at": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
                "level": record.levelname.lower(), "logger": record.name, "msg": record.getMessage()}
        if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) == len(ACCESS):
            line.update(zip(ACCESS, record.args))
        if fields := getattr(record, "fields", None):  # agents.trace puts its event here
            line.update(fields)
        if record.exc_info:
            line["error"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str, ensure_ascii=False)


def json_logs() -> bool:
    return os.getenv("LOG_FORMAT", "").strip().lower() == "json"


def setup() -> None:
    """Called at start, after uvicorn set up its own loggers: one JSON handler on the root, everything flows into it."""
    if not json_logs():
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "verixa.agents"):
        lg = logging.getLogger(name)
        lg.handlers[:] = [h for h in lg.handlers if isinstance(h, logging.FileHandler)]  # the agent trace file stays
        lg.propagate = True
