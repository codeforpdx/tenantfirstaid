"""The application's configuration: the composition of every half of it.

Building :data:`SINGLETON` at import is what makes the app fail fast on a bad
environment, and it is also why this module holds nothing else. Importing it
costs a complete, valid environment, so anything a narrower caller might want --
the GCP identity, the datastores, the model settings, the authored text -- lives
in :mod:`~tenantfirstaid.google_auth`, :mod:`~tenantfirstaid.datastores`,
:mod:`~tenantfirstaid.google_models` and :mod:`~tenantfirstaid.constants`
respectively. Only something that needs the whole application belongs here.
"""

from typing import TYPE_CHECKING, Final, Optional

from .datastores import DATASTORE_PREFIX, CorpusConfig, DatastoreKey
from .google_auth import GcpEnvironment
from .google_models import (
    Gemini25ModelConfig,
    GeminiHeliumModelConfig,
    ModelConfig,
)

if TYPE_CHECKING:
    from google.oauth2 import service_account
    from google.oauth2.credentials import Credentials


class _AppConfig:
    """Validated Google Cloud configuration, read once from the environment.

    A single instance, :data:`SINGLETON`, is built at import time and holds every
    setting the LLM and RAG retrieval need. Required values are read from the
    environment (raising if unset or empty); the model-tuning knobs are fixed in
    code for reproducible legal output. The attributes below are the individual
    pseudo-constants exposed as ``SINGLETON.<NAME>``.
    """

    # Note: these are instance attributes stored in __slots__ (assigned in
    # __init__). The bare annotations below carry their types and docs for the
    # API reference without creating class-level values (which __slots__ forbids).
    __slots__ = (
        "_gcp",
        "MODEL_NAME",
        "VERTEX_AI_DATASTORES",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "SHOW_MODEL_THINKING",
        "SAFETY_SETTINGS",
        "MODEL_TEMPERATURE",
        "TOP_P",
        "MAX_TOKENS",
        "THINKING_BUDGET",
        "THINKING_LEVEL",
    )

    MODEL_NAME: str
    """Gemini model identifier (env ``MODEL_NAME``, required)."""
    VERTEX_AI_DATASTORES: dict[str, str]
    """Datastore name -> id, parsed from every ``VERTEX_AI_DATASTORE_*`` var; ``laws`` is required."""
    GOOGLE_CLOUD_PROJECT: str
    """GCP project ID (env ``GOOGLE_CLOUD_PROJECT``, required)."""
    GOOGLE_CLOUD_LOCATION: str
    """Vertex AI compute region for the LLM (env ``GOOGLE_CLOUD_LOCATION``, required)."""
    GOOGLE_APPLICATION_CREDENTIALS: str
    """GCP credentials: a file path or inline JSON (env ``GOOGLE_APPLICATION_CREDENTIALS``, required)."""
    SHOW_MODEL_THINKING: bool
    """Whether to stream model reasoning as ``ReasoningChunk``s (env ``SHOW_MODEL_THINKING``, default false)."""
    SAFETY_SETTINGS: dict
    """Gemini harm-category thresholds; all set to OFF so statutory discussion is not blocked."""
    MODEL_TEMPERATURE: Optional[float]
    """Sampling temperature: 0.1 on Gemini 2.5; ``None`` (model default, ~1.0) on Gemini Helium."""
    TOP_P: Optional[float]
    """Nucleus-sampling top-p: 0.1 on Gemini 2.5; ``None`` (model default) on Gemini Helium."""
    MAX_TOKENS: int
    """Maximum output tokens per response."""
    THINKING_BUDGET: Optional[int]
    """Gemini 2.5 thinking-token budget (``-1`` is dynamic); ``None`` on Gemini Helium."""
    THINKING_LEVEL: Optional[str]
    """Gemini Helium thinking level (``None`` uses the model default); ``None`` on 2.5."""

    def __init__(self) -> None:
        """Compose the corpus and model configurations into the application's settings.

        Flattens both onto this object so callers need not know which half a
        setting came from, and adds the one requirement neither half states on
        its own: :attr:`~tenantfirstaid.datastores.DatastoreKey.LAWS` must be
        configured, since the application cannot answer a question without
        primary law.

        Raises:
            ValueError: If any required environment variable is missing, empty, or invalid.
            NotImplementedError: If ``MODEL_NAME`` names a Gemini family this
                application cannot flatten.
        """
        # Read once and passed in, so the identity this object exposes is the one
        # the corpus was resolved against. GcpEnvironment loads .env as a side effect.
        _gcp = GcpEnvironment.from_env()
        self._gcp: Final[GcpEnvironment] = _gcp
        """Kept so :meth:`load_credentials` reuses the identity already read here,
        rather than a caller reading a fresh one -- see that method."""
        _corpus = CorpusConfig.from_env(_gcp)
        # No identity argument: the model settings involve no project.
        _model = ModelConfig.from_env()

        # Flattened rather than exposed as `.corpus` and `.model`: every caller of
        # this object wants both halves, so nesting would expose a structure they
        # have no decision to make about.
        #
        # Note: assign explicitly since typecheckers do not understand slotted
        #       attributes that are assigned by __setattr__()
        self.GOOGLE_CLOUD_PROJECT: Final[str] = _gcp.project
        self.GOOGLE_CLOUD_LOCATION: Final[str] = _gcp.location
        self.GOOGLE_APPLICATION_CREDENTIALS: Final[str] = _gcp.credentials_source

        self.VERTEX_AI_DATASTORES: Final[dict[str, str]] = dict(_corpus.datastores)
        # Required here rather than in CorpusConfig, because it is a fact about this
        # application and not about the corpus configuration. `vertex_ai_search
        # --datastore <id>` reads the same configuration and needs no LAWS entry.
        if DatastoreKey.LAWS not in self.VERTEX_AI_DATASTORES:
            raise ValueError(
                f"[{DATASTORE_PREFIX}LAWS] environment variable is not set."
            )

        self.MODEL_NAME: Final[str] = _model.model_name
        self.SHOW_MODEL_THINKING: Final[bool] = _model.show_thinking
        self.SAFETY_SETTINGS: Final[dict] = _model.safety_settings
        self.MODEL_TEMPERATURE: Final[Optional[float]] = _model.temperature
        self.TOP_P: Final[Optional[float]] = _model.top_p
        self.MAX_TOKENS: Final[int] = _model.max_tokens
        # Only 2.5 has a thinking budget; Helium uses thinking_level (None = model default).
        self.THINKING_BUDGET: Final[Optional[int]] = (
            _model.thinking_budget if isinstance(_model, Gemini25ModelConfig) else None
        )
        self.THINKING_LEVEL: Final[Optional[str]] = (
            _model.thinking_level
            if isinstance(_model, GeminiHeliumModelConfig)
            else None
        )

    def load_credentials(self) -> "Credentials | service_account.Credentials":
        """Load the credentials this configuration's identity names.

        Delegates to the ``GcpEnvironment`` read in ``__init__`` rather than
        rereading ``GOOGLE_APPLICATION_CREDENTIALS`` from the environment, so a
        caller going through ``SINGLETON`` gets the identity this object actually
        exposes -- and so the test suite's autouse fixture, which patches
        ``GcpEnvironment.load_credentials``, covers this path too.

        Raises:
            ValueError: If the value is neither a readable credentials file nor
                parseable inline JSON.
        """
        return self._gcp.load_credentials()


SINGLETON: Final = _AppConfig()
"""Module singleton: validated Google Cloud configuration loaded at import time."""
