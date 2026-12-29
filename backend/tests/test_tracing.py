"""Tracing loads on deployed servers and stays off elsewhere."""

import os
import subprocess
import sys

import pytest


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


def test_features_that_upload_user_content_stay_off():
    features = [
        "DD_REMOTE_CONFIGURATION_ENABLED",
        "DD_EXCEPTION_REPLAY_ENABLED",
        "DD_LLMOBS_ENABLED",
    ]
    env = {k: v for k, v in os.environ.items() if not k.startswith("DD_")}
    env |= {name: "true" for name in features}
    env |= {
        "ENV": "prod",
        "DD_TRACE_ENABLED": "false",
        "DD_INSTRUMENTATION_TELEMETRY_ENABLED": "false",
    }
    script = """
import tenantfirstaid
from ddtrace.internal.settings._config import config
from ddtrace.internal.settings.exception_replay import config as replay
from ddtrace.llmobs import LLMObs
print(config._remote_config_enabled, replay.enabled, LLMObs.enabled)
"""

    result = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.split() == ["False", "False", "False"]
