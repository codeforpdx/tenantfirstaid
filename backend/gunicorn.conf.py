"""Gunicorn settings that gunicorn loads from its working directory.

On a server that reports to Datadog, which is one with ``DD_ENV`` set, every
log line is written as one JSON object. Datadog reads the environment tag and
the trace and span IDs from its ``dd`` field, and a traceback stays in the same
entry as its message.

This file does not import ``tenantfirstaid``: the package loads ddtrace when it
is imported, and the gunicorn master process should not.
"""

import json
import logging
import os
from datetime import datetime, timezone

from gunicorn.glogging import Logger


class JsonFormatter(logging.Formatter):
    """Format a log record as the JSON that Datadog parses."""

    def format(self, record: logging.LogRecord) -> str:
        """Format one record.

        Args:
            record: Log record to format.

        Returns:
            A JSON object on a single line.
        """
        dd = {"env": os.environ.get("DD_ENV"), "service": os.environ.get("DD_SERVICE")}
        # ddtrace adds these to each record, with "0" for the IDs outside a trace.
        for key, value in record.__dict__.items():
            if key.startswith("dd.") and value not in ("", "0", 0):
                dd[key.removeprefix("dd.")] = value

        entry = {
            "timestamp": datetime.fromtimestamp(
                record.created, timezone.utc
            ).isoformat(),
            "levelname": record.levelname,
            "name": record.name,
            "filename": record.filename,
            "lineno": record.lineno,
            "process": {"id": record.process},
            "message": record.getMessage(),
            "dd": {key: value for key, value in dd.items() if value},
        }
        if record.exc_info:
            entry["error"] = {"stack": self.formatException(record.exc_info)}
        return json.dumps(entry, default=str)


class JsonLogger(Logger):
    """Gunicorn's logger, writing JSON for its own lines and the application's."""

    def setup(self, cfg) -> None:
        """Set up gunicorn's handlers, then make every handler write JSON.

        Args:
            cfg: Gunicorn's configuration.
        """
        super().setup(cfg)
        for log in (self.error_log, self.access_log):
            for handler in log.handlers:
                handler.setFormatter(JsonFormatter())

        # Workers inherit this handler, so the application's configure_logging()
        # finds one and adds none. It then sets no level either, so set it here.
        root = logging.getLogger()
        if not root.handlers:
            root.addHandler(logging.StreamHandler())
        for handler in root.handlers:
            handler.setFormatter(JsonFormatter())
        root.setLevel(logging.INFO)


# Gunicorn reads this name from the module. Listing it as an export tells code
# scanners, which see no other use of it, that it is not dead.
__all__ = ["logger_class"]

# The second value is gunicorn's own default.
logger_class = JsonLogger if os.environ.get("DD_ENV") else "gunicorn.glogging.Logger"
