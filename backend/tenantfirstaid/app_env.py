"""Which kind of environment the backend is running in, from the ``ENV`` variable."""

import os
from collections.abc import Mapping
from enum import StrEnum


class AppEnv(StrEnum):
    """The values ``ENV`` can take."""

    DEV = "dev"
    """A developer's machine, and CI. This is the default when ``ENV`` is unset."""
    STAGING = "staging"
    """The staging server."""
    PROD = "prod"
    """The production server."""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "AppEnv":
        """Read ``ENV``.

        Args:
            env: The variables to read. Defaults to the process environment.

        Returns:
            The environment named by ``ENV``, or ``DEV`` if it is unset.

        Raises:
            ValueError: ``ENV`` is set to something else, including nothing.
        """
        value = (os.environ if env is None else env).get("ENV", cls.DEV)
        try:
            return cls(value)
        except ValueError:
            valid = ", ".join(cls)
            raise ValueError(f"ENV is {value!r}; it must be one of: {valid}.") from None
