"""The model half of the configuration: which Gemini model, and how to call it.

Apart from :mod:`tenantfirstaid.config` for the same reason
:class:`~tenantfirstaid.datastores.CorpusConfig` is: importing that module builds
the application singleton, so anything living there needs a complete app
environment to reach.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, ClassVar, Mapping, Optional

from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from langchain_google_genai import (
    ChatGoogleGenerativeAI,
    HarmBlockThreshold,
    HarmCategory,
)

from .google_auth import load_env_file


def _strtobool(val: Optional[str]) -> bool:
    """Convert a string representation of truth to true (1) or false (0).

    True values are 'y', 'yes', 't', 'true', 'on', and '1';
    False values are 'n', 'no', 'f', 'false', 'off', and '0', or None.
    Surrounding whitespace is stripped before matching.

    Args:
        val: String value to parse as boolean, or None.

    Returns:
        True if val is a true value, False if val is a false value or None.

    Raises:
        ValueError: If val is not a recognized truth value.
    """

    if val is None:
        return False

    # credit to SO: https://stackoverflow.com/a/79879247
    val = val.strip().lower()
    if val in ("y", "yes", "t", "true", "on", "1"):
        return True
    if val in ("n", "no", "f", "false", "off", "0"):
        return False
    raise ValueError(f"Invalid truth value {val!r}")


_SAFETY_SETTINGS_ALL_OFF: frozendict[HarmCategory, HarmBlockThreshold] = frozendict(
    {
        HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT: HarmBlockThreshold.OFF,
        HarmCategory.HARM_CATEGORY_HARASSMENT: HarmBlockThreshold.OFF,
        HarmCategory.HARM_CATEGORY_HATE_SPEECH: HarmBlockThreshold.OFF,
        HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT: HarmBlockThreshold.OFF,
        HarmCategory.HARM_CATEGORY_UNSPECIFIED: HarmBlockThreshold.OFF,
    }
)


@dataclass(frozen=True)
class ModelConfig:
    """What every Gemini family needs in order to be called.

    The sibling of :class:`~tenantfirstaid.datastores.CorpusConfig`, which only
    the application composes with. It carries no
    :class:`~tenantfirstaid.google_auth.GcpEnvironment` because a model call's
    identity comes from whoever builds the client, where a datastore's is part of
    its resource path.

    Only settings that survive a change of family belong here; one whose *field* a
    later family would not want goes on that family's class instead.
    """

    MODEL_NAME_PREFIX: ClassVar[str]
    """The ``MODEL_NAME`` prefix this family answers to; see :meth:`from_env`."""

    model_name: str
    """Gemini model identifier (env ``MODEL_NAME``, required)."""
    show_thinking: bool
    """Whether to stream model reasoning as ``ReasoningChunk``s (env ``SHOW_MODEL_THINKING``)."""
    safety_settings: dict
    """Gemini harm-category thresholds; all set to OFF so statutory discussion is not blocked."""
    temperature: Optional[float]
    """Sampling temperature; ``None`` leaves it to the model's default."""
    top_p: Optional[float]
    """Nucleus-sampling top-p; ``None`` leaves it to the model's default."""
    max_tokens: int
    """Maximum output tokens per response."""

    @classmethod
    def _for_model_name(cls, model_name: str, env: Mapping[str, str]) -> ModelConfig:
        """Build this family's settings for ``model_name``, reading ``env`` for any rest.

        ``env`` is the snapshot :meth:`from_env` already took, passed on so that a
        family reads the same view the dispatch did.
        """
        raise NotImplementedError

    @classmethod
    def matches(cls, model_name: str) -> bool:
        """Return whether ``model_name`` belongs to this family."""
        if cls.MODEL_NAME_PREFIX.endswith("-"):
            return model_name.startswith(cls.MODEL_NAME_PREFIX)
        return model_name == cls.MODEL_NAME_PREFIX or model_name.startswith(
            f"{cls.MODEL_NAME_PREFIX}-"
        )

    @classmethod
    def from_env(cls) -> ModelConfig:
        """Read the model configuration from the environment.

        Dispatches over :data:`_FAMILIES` and refuses anything no family claims,
        so an unsupported ``MODEL_NAME`` fails at startup rather than silently
        running on another family's settings.

        Raises:
            ValueError: If ``MODEL_NAME`` is unset or empty, or
                ``SHOW_MODEL_THINKING`` is not a recognized truth value. Never for
                a missing datastore.
            NotImplementedError: If ``MODEL_NAME`` names a family this code does
                not implement.
        """
        env = load_env_file()
        # Stripped so a value like " gemini-2.5-pro" resolves rather than failing
        # the prefix match below with a confusing "unsupported family" error --
        # the same treatment GcpEnvironment.from_env gives its variables.
        model_name = (env.get("MODEL_NAME") or "").strip()
        if not model_name:
            raise ValueError(
                "[MODEL_NAME] environment variable is not set or is empty."
            )

        for family in _FAMILIES:
            if family.matches(model_name):
                return family._for_model_name(model_name, env)
        supported = ", ".join(f.MODEL_NAME_PREFIX for f in _FAMILIES)
        raise NotImplementedError(
            f"[MODEL_NAME] {model_name!r} is not a supported model family. "
            f"Supported: {supported}."
        )

    def thinking_settings(self) -> dict[str, Any]:
        """Return this family's thinking arguments for ``ChatGoogleGenerativeAI``."""
        raise NotImplementedError

    def build_llm(
        self,
        *,
        credentials: Credentials | service_account.Credentials,
        project: str,
        location: str,
    ) -> ChatGoogleGenerativeAI:
        """Build the chat client for this model, called as the given GCP identity."""
        return ChatGoogleGenerativeAI(
            model=self.model_name,
            max_tokens=self.max_tokens,
            credentials=credentials,
            project=project,
            location=location,
            safety_settings=self.safety_settings,
            temperature=self.temperature,
            top_p=self.top_p,
            seed=0,
            include_thoughts=self.show_thinking,
            **self.thinking_settings(),
        )


@dataclass(frozen=True)
class Gemini25ModelConfig(ModelConfig):
    """The Gemini 2.5 family: settings whose *shape*, not merely whose values, is 2.5's.

    Every value apart from ``MODEL_NAME`` is fixed in code, so the tuning is
    reproducible across deployments.

    :attr:`thinking_budget` is here rather than on the base because later
    families express thinking as a discrete ``thinking_level``, so the field
    itself does not survive the transition.
    """

    MODEL_NAME_PREFIX: ClassVar[str] = "gemini-2.5-"
    """Matches ``gemini-2.5-pro``, ``gemini-2.5-flash`` and the rest of the family."""

    THINKING_BUDGET_DYNAMIC: ClassVar[int] = -1
    """Sentinel for :attr:`thinking_budget`: let Gemini size it by query complexity.

    On the class rather than at module level because it is meaningless apart from
    the 2.5-shaped field it qualifies.
    """

    thinking_budget: int
    """Gemini thinking-token budget; see :attr:`THINKING_BUDGET_DYNAMIC`."""

    @classmethod
    def _for_model_name(
        cls, model_name: str, env: Mapping[str, str]
    ) -> Gemini25ModelConfig:
        return cls(
            model_name=model_name,
            show_thinking=_strtobool(env.get("SHOW_MODEL_THINKING", "false")),
            safety_settings=dict(_SAFETY_SETTINGS_ALL_OFF),
            # Low temperature for consistent legal citation output.
            # Gemini 2.5 default is 0.7; Gemini 3+ defaults to 1.0.
            # https://reference.langchain.com/python/integrations/langchain_google_genai/ChatGoogleGenerativeAI/#langchain_google_genai.ChatGoogleGenerativeAI.temperature
            temperature=float(0.1),
            top_p=float(0.1),
            max_tokens=65535,
            thinking_budget=cls.THINKING_BUDGET_DYNAMIC,
        )

    def thinking_settings(self) -> dict[str, Any]:
        return {"thinking_budget": self.thinking_budget}


class ThinkingLevel(StrEnum):
    """Thinking depths ``ChatGoogleGenerativeAI`` accepts."""

    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True)
class GeminiHeliumModelConfig(ModelConfig):
    """The Gemini Helium family, i.e. ``gemini-helium``.

    Temperature (~1.0 default) and top-p are left to the model's defaults.
    Thinking depth is a discrete :attr:`thinking_level` (replacing 2.5's
    ``thinking_budget``). See ``backend/evaluate/model-comparison-2026-12-10.md``
    for the evaluation behind these settings.
    """

    MODEL_NAME_PREFIX: ClassVar[str] = "gemini-helium"
    """Matches ``gemini-helium`` and any hyphenated variants (e.g. ``gemini-helium-001``)."""

    thinking_level: ThinkingLevel
    """Fixed at ``medium`` to balance interactive chat latency and legal accuracy."""

    @classmethod
    def _for_model_name(
        cls, model_name: str, env: Mapping[str, str]
    ) -> GeminiHeliumModelConfig:
        # TODO: Once langchain-google-genai adds Helium (not as of 2026-12-25), use its
        # defaults for temperature, top_p, max_tokens; keep safety_settings and
        # ThinkingLevel.MEDIUM.
        return cls(
            thinking_level=ThinkingLevel.MEDIUM,
            model_name=model_name,
            show_thinking=_strtobool(env.get("SHOW_MODEL_THINKING", "false")),
            safety_settings=dict(_SAFETY_SETTINGS_ALL_OFF),
            temperature=None,
            top_p=None,
            max_tokens=65535,
        )

    def thinking_settings(self) -> dict[str, Any]:
        return {"thinking_level": self.thinking_level}


_FAMILIES: tuple[type[ModelConfig], ...] = (
    Gemini25ModelConfig,
    GeminiHeliumModelConfig,
)
"""Every family this code implements, in the order ``from_env`` tries them.

Explicit rather than ``ModelConfig.__subclasses__()``, so support is stated rather
than inferred from which modules happen to have been imported.
"""
