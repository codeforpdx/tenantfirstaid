"""Tenant First Aid backend package."""

import os

# Deployed servers set ENV. ddtrace patches libraries as they are imported, so it
# has to load before anything else in the package.
if os.environ.get("ENV", "dev") != "dev":
    import ddtrace.auto  # noqa: F401
