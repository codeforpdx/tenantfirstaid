"""Load ddtrace so that what users type does not reach Datadog.

The imports of ddtrace are inside :func:`start_tracing`, because importing this
module must not load it.
"""

import logging
import os

logger = logging.getLogger(__name__)

FEATURES_OFF = (
    # Lets the Datadog UI switch other features on.
    "DD_REMOTE_CONFIGURATION_ENABLED",
    # These two upload local variables. The second also restarts remote configuration.
    "DD_EXCEPTION_REPLAY_ENABLED",
    "DD_DYNAMIC_INSTRUMENTATION_ENABLED",
    # Uploads whole chats.
    "DD_LLMOBS_ENABLED",
    # Datadog's security products inspect request data.
    "DD_APPSEC_ENABLED",
    "DD_IAST_ENABLED",
)
"""ddtrace features that are kept off."""

_ERROR_TEXT = ("error.message", "error.stack")


def start_tracing() -> None:
    """Load ddtrace, unless the server's Datadog config forces a feature on.

    This must run before the libraries to be traced are imported.
    """
    for name in FEATURES_OFF:
        os.environ[name] = "false"

    # Datadog's fleet-managed config file ranks above environment variables, so
    # the only way to keep a feature it turns on off is not to trace.
    from ddtrace.internal.settings._core import FLEET_CONFIG

    forced = [
        name
        for name in FEATURES_OFF
        if str(FLEET_CONFIG.get(name, "false")).lower() not in ("false", "0")
    ]
    if forced:
        logger.warning(
            "Not tracing, because the server's Datadog fleet config sets %s.",
            ", ".join(forced),
        )
        return

    import ddtrace.auto  # noqa: F401
    from ddtrace.trace import Span, TraceFilter, tracer

    class DropErrorText(TraceFilter):
        """Remove error messages and stacks, which can quote what a user typed."""

        def process_trace(self, trace: list[Span]) -> list[Span]:
            for span in trace:
                for key in _ERROR_TEXT:
                    if span._has_attribute(key):
                        span._remove_attribute(key)
            return trace

    tracer.configure(trace_processors=[DropErrorText()])
