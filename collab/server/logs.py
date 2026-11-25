"""The server's logs: one JSON object per line on standard output, for the server's own messages, uvicorn's and one
per request (method, path without the query, status, duration, client address). Query strings are never logged:
the sign-in callback carries Atlassian's one-time code in it."""

import json
import logging
import sys
import time
from datetime import UTC, datetime

from fastapi import Request

log = logging.getLogger("collab")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
               "level": record.levelname.lower(), "logger": record.name, "message": record.getMessage()}
        out.update(getattr(record, "fields", {}))
        if record.exc_info:
            out["error"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False)


def setup() -> None:
    """Send every log record (the server's and uvicorn's) to standard output as JSON lines."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").disabled = True  # requests are logged by log_requests
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)  # one line per plugin on every start


async def log_requests(request: Request, call_next):
    """Log each request when its response starts (for an event stream: when it opens)."""
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        log.info("request", extra={"fields": {
            "method": request.method, "path": request.url.path, "status": status,
            "ms": round((time.perf_counter() - start) * 1000, 1),
            "client": request.client.host if request.client else None}})
