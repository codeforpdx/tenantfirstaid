"""Tenant First Aid backend package."""

import os

from .app_env import AppEnv

# Only deployed servers are traced. ddtrace patches libraries as they are
# imported, so it has to load before anything else in the package. This also
# traces the scripts that import the package from a shell with ENV set to a
# server value.
if AppEnv.from_env() is not AppEnv.DEV:
    # These ddtrace features upload what users typed, and Datadog can switch them
    # on remotely. They are overwritten here, so that the server cannot enable
    # them either.
    os.environ["DD_REMOTE_CONFIGURATION_ENABLED"] = "false"
    os.environ["DD_EXCEPTION_REPLAY_ENABLED"] = "false"
    os.environ["DD_LLMOBS_ENABLED"] = "false"

    import ddtrace.auto  # noqa: F401
