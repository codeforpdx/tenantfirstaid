"""The application's configuration: the composition of every half of it.

Building :data:`SINGLETON` at import is what makes the app fail fast on a bad
environment, and it is also why this module holds nothing else. Importing it
costs a complete, valid environment, so anything a narrower caller might want --
the GCP identity, the datastores, the model settings, the authored text -- lives
in :mod:`~tenantfirstaid.google_auth`, :mod:`~tenantfirstaid.datastores`,
:mod:`~tenantfirstaid.google_models` and :mod:`~tenantfirstaid.constants`
respectively. Only something that needs the whole application belongs here.
"""

from typing import TYPE_CHECKING, Final

from .datastores import DATASTORE_PREFIX, CorpusConfig, DatastoreKey
from .google_auth import GcpEnvironment
from .google_models import ModelConfig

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
        "MODEL",
        "VERTEX_AI_DATASTORES",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "GOOGLE_APPLICATION_CREDENTIALS",
    )

    MODEL: ModelConfig
    """The model family ``MODEL_NAME`` selects, with its settings; builds the LLM client."""
    VERTEX_AI_DATASTORES: dict[str, str]
    """Datastore name -> id, parsed from every ``VERTEX_AI_DATASTORE_*`` var; ``laws`` is required."""
    GOOGLE_CLOUD_PROJECT: str
    """GCP project ID (env ``GOOGLE_CLOUD_PROJECT``, required)."""
    GOOGLE_CLOUD_LOCATION: str
    """Vertex AI compute region for the LLM (env ``GOOGLE_CLOUD_LOCATION``, required)."""
    GOOGLE_APPLICATION_CREDENTIALS: str
    """GCP credentials: a file path or inline JSON (env ``GOOGLE_APPLICATION_CREDENTIALS``, required)."""

    def __init__(self) -> None:
        """Compose the corpus and model configurations into the application's settings.

        Flattens the corpus half onto this object, keeps the model half whole as
        :attr:`MODEL`, and adds the one requirement neither half states on its own:
        :attr:`~tenantfirstaid.datastores.DatastoreKey.LAWS` must be configured,
        since the application cannot answer a question without primary law.

        Raises:
            ValueError: If any required environment variable is missing, empty, or invalid.
            NotImplementedError: If ``MODEL_NAME`` names a Gemini family this
                application does not implement.
        """
        # Read once and passed in, so the identity this object exposes is the one
        # the corpus was resolved against. GcpEnvironment loads .env as a side effect.
        _gcp = GcpEnvironment.from_env()
        self._gcp: Final[GcpEnvironment] = _gcp
        """Kept so :meth:`load_credentials` reuses the identity already read here,
        rather than a caller reading a fresh one -- see that method."""
        _corpus = CorpusConfig.from_env(_gcp)
        # No identity argument: the model settings involve no project. Kept whole
        # rather than flattened, because its fields differ between model families.
        self.MODEL: Final[ModelConfig] = ModelConfig.from_env()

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
