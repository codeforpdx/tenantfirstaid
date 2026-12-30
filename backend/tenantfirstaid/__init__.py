"""Tenant First Aid backend package."""

from .app_env import AppEnv
from .tracing import start_tracing

# Only deployed servers are traced. ddtrace patches libraries as they are
# imported, so it has to load before anything else in the package. This also
# traces the scripts that import the package from a shell with ENV set to a
# server value.
if AppEnv.from_env() is not AppEnv.DEV:
    start_tracing()
