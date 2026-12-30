"""Tests for the gunicorn settings in ``gunicorn.conf.py``."""

import json
import logging
import runpy
import sys
from pathlib import Path

import pytest

CONF = str(Path(__file__).parents[1] / "gunicorn.conf.py")


def load(monkeypatch: pytest.MonkeyPatch, dd_env: str | None) -> dict:
    """Run the settings file as gunicorn does, with ``DD_ENV`` set or unset."""
    if dd_env is None:
        monkeypatch.delenv("DD_ENV", raising=False)
    else:
        monkeypatch.setenv("DD_ENV", dd_env)
    return runpy.run_path(CONF)


def record(**extra) -> logging.LogRecord:
    """Build a log record with extra attributes, as ddtrace adds them."""
    made = logging.LogRecord("app", logging.INFO, "chat.py", 7, "hi %s", ("x",), None)
    made.__dict__.update(extra)
    return made


def test_dev_keeps_the_default_logger(monkeypatch):
    assert load(monkeypatch, None)["logger_class"] == "gunicorn.glogging.Logger"


def test_a_server_logs_json(monkeypatch):
    conf = load(monkeypatch, "staging")
    assert conf["logger_class"] is conf["JsonLogger"]


def test_line_carries_env_and_trace_ids(monkeypatch):
    conf = load(monkeypatch, "staging")
    ids = {"dd.trace_id": "abc", "dd.span_id": "123", "dd.version": ""}
    line = json.loads(conf["JsonFormatter"]().format(record(**ids)))
    assert line["message"] == "hi x"
    assert line["levelname"] == "INFO"
    assert line["dd"]["env"] == "staging"
    assert line["dd"]["trace_id"] == "abc"
    assert line["dd"]["span_id"] == "123"
    assert "version" not in line["dd"]


def test_line_outside_a_trace_has_no_ids(monkeypatch):
    conf = load(monkeypatch, "prod")
    ids = {"dd.trace_id": "0", "dd.span_id": "0"}
    line = json.loads(conf["JsonFormatter"]().format(record(**ids)))
    assert line["dd"]["env"] == "prod"
    assert "trace_id" not in line["dd"]
    assert "span_id" not in line["dd"]


def test_traceback_stays_on_one_line(monkeypatch):
    conf = load(monkeypatch, "prod")
    try:
        raise ValueError("boom")
    except ValueError:
        failed = logging.LogRecord(
            "app", logging.ERROR, "chat.py", 7, "failed", (), sys.exc_info()
        )
    text = conf["JsonFormatter"]().format(failed)
    assert "\n" not in text
    assert "ValueError: boom" in json.loads(text)["error"]["stack"]
