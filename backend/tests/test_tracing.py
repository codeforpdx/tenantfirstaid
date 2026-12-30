"""Tracing loads on deployed servers and stays off elsewhere."""

import os
import subprocess
import sys

import pytest

# Written out here, so that dropping one from tracing.py fails these tests.
FEATURES_OFF = (
    "DD_REMOTE_CONFIGURATION_ENABLED",
    "DD_EXCEPTION_REPLAY_ENABLED",
    "DD_DYNAMIC_INSTRUMENTATION_ENABLED",
    "DD_LLMOBS_ENABLED",
    "DD_APPSEC_ENABLED",
    "DD_IAST_ENABLED",
)


@pytest.mark.parametrize(
    ("env_name", "traced"),
    [(None, False), ("dev", False), ("staging", True), ("prod", True)],
)
def test_ddtrace_loads_only_on_servers(env_name, traced):
    env = {
        k: v for k, v in os.environ.items() if k != "ENV" and not k.startswith("DD_")
    }
    # Keep the child from trying to reach a Datadog agent.
    env |= {
        "DD_TRACE_ENABLED": "false",
        "DD_INSTRUMENTATION_TELEMETRY_ENABLED": "false",
    }
    if env_name:
        env["ENV"] = env_name

    # A fresh interpreter, because importing ddtrace.auto patches the whole process.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, tenantfirstaid; print('ddtrace' in sys.modules)",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == str(traced)


def _run_on_a_server(script, **extra):
    """Run a script in a fresh interpreter that counts as a production server."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("DD_")}
    env |= {"ENV": "prod", "DD_INSTRUMENTATION_TELEMETRY_ENABLED": "false"}
    env |= extra
    return subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )


def test_features_that_upload_user_content_stay_off():
    script = f"""
import os
import tenantfirstaid
from ddtrace.internal.remoteconfig.worker import remoteconfig_poller
from ddtrace.internal.settings._config import config
from ddtrace.internal.settings.exception_replay import config as replay
from ddtrace.llmobs import LLMObs
print(config._remote_config_enabled, replay.enabled, LLMObs.enabled)
print(remoteconfig_poller.status.name, {{os.environ[n] for n in {FEATURES_OFF!r}}})
"""

    result = _run_on_a_server(
        script,
        **{name: "true" for name in FEATURES_OFF},
        DD_TRACE_ENABLED="false",
    )

    assert result.stdout.splitlines() == ["False False False", "STOPPED {'false'}"]


@pytest.mark.parametrize("name", FEATURES_OFF)
def test_a_fleet_config_that_forces_a_feature_on_stops_tracing(name):
    # Stands in for the file Datadog manages on a server.
    script = f"""
import sys
from ddtrace.internal.settings._core import FLEET_CONFIG
FLEET_CONFIG["{name}"] = "true"
import tenantfirstaid
print("ddtrace.auto" in sys.modules)
"""

    result = _run_on_a_server(script)

    assert result.stdout.strip() == "False"
    assert name in result.stderr


def test_error_text_is_not_sent():
    # A stand-in for the Datadog agent keeps what ddtrace sends to it.
    script = """
import os, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sent = []

class Agent(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self):
        sent.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    do_GET = do_PUT = do_POST = reply

server = ThreadingHTTPServer(("127.0.0.1", 0), Agent)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ["DD_TRACE_AGENT_URL"] = f"http://127.0.0.1:{server.server_port}"

import tenantfirstaid
from ddtrace.trace import tracer

try:
    with tracer.trace("request"):
        raise ValueError("PRIVATE_TEXT")
except ValueError:
    pass
tracer.flush()
tracer.shutdown()
blob = b"".join(sent)
print(b"ValueError" in blob, b"PRIVATE_TEXT" in blob, b"error.stack" in blob)
"""

    result = _run_on_a_server(script)

    assert result.stdout.strip() == "True False False"
