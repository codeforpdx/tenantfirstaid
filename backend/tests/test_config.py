"""Tests for the composed application configuration singleton."""

import logging
import re
from unittest.mock import patch

import pytest
from google.oauth2.credentials import Credentials

from tenantfirstaid.config import _AppConfig
from tenantfirstaid.google_models import (
    Gemini25ModelConfig,
    GeminiHeliumModelConfig,
    ModelConfig,
)


class TestAppConfig:
    @pytest.fixture
    def no_env_file(self):
        # Force the "no .env" code path so the test relies purely on the
        # ambient os.environ injected by patch.dict.
        with patch("tenantfirstaid.google_auth.Path.exists", return_value=False):
            yield

    @pytest.fixture
    def silence_missing_env_warning(self, caplog):
        # The "no .env" path emits a warning; tests that don't want to assert
        # on it can opt into this fixture to keep test output clean.
        caplog.set_level(logging.CRITICAL, logger="tenantfirstaid.google_auth")

    REQUIRED_ENV = {
        "MODEL_NAME": "gemini-2.5-pro",
        "VERTEX_AI_DATASTORE_LAWS": "test-datastore",
        "GOOGLE_CLOUD_PROJECT": "test-project",
        "GOOGLE_CLOUD_LOCATION": "us-central1",
        "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/creds.json",
    }

    @patch.dict("os.environ", REQUIRED_ENV, clear=False)
    def test_init_with_all_vars(self, no_env_file, silence_missing_env_warning):
        singleton = _AppConfig()
        assert singleton.MODEL.model_name == "gemini-2.5-pro"
        assert singleton.GOOGLE_CLOUD_PROJECT == "test-project"
        assert singleton.VERTEX_AI_DATASTORES["laws"] == "test-datastore"

    @pytest.mark.parametrize("missing_var", REQUIRED_ENV.keys())
    def test_missing_required_var_raises(
        self, missing_var, no_env_file, silence_missing_env_warning
    ):
        env = {k: v for k, v in self.REQUIRED_ENV.items() if k != missing_var}
        with patch.dict("os.environ", env, clear=True):
            with pytest.raises(ValueError, match="environment variable is not set"):
                _AppConfig()

    @pytest.mark.parametrize(
        "identity_var",
        [
            "GOOGLE_CLOUD_PROJECT",
            "GOOGLE_CLOUD_LOCATION",
            "GOOGLE_APPLICATION_CREDENTIALS",
        ],
    )
    def test_whitespace_only_identity_var_is_treated_as_unset(
        self, identity_var, no_env_file, silence_missing_env_warning
    ):
        """Otherwise it is carried into a resource path and fails much later."""
        env = {**self.REQUIRED_ENV, identity_var: "   "}
        with patch.dict("os.environ", env, clear=True):
            with pytest.raises(ValueError, match=f"\\[{identity_var}\\]"):
                _AppConfig()

    def test_surrounding_whitespace_is_stripped(
        self, no_env_file, silence_missing_env_warning
    ):
        env = {**self.REQUIRED_ENV, "GOOGLE_CLOUD_PROJECT": "  test-project\n"}
        with patch.dict("os.environ", env, clear=True):
            assert _AppConfig().GOOGLE_CLOUD_PROJECT == "test-project"

    @pytest.mark.parametrize("env_name", ["prod", "staging"])
    def test_missing_env_file_is_silent_on_servers(self, no_env_file, capsys, env_name):
        with patch.dict("os.environ", {**self.REQUIRED_ENV, "ENV": env_name}):
            _AppConfig()
        assert "No .env file found" not in capsys.readouterr().err

    def test_missing_env_file_emits_warning_with_resolved_path(
        self, no_env_file, capsys
    ):
        # The warning goes out through `temporary_formatted_handler`, which
        # suspends propagation to the root logger for the call's duration (so
        # the message isn't also printed via Python's `lastResort` handler).
        # `caplog` only attaches its capturing handler to loggers that are
        # already non-propagating when the test starts, so it can't see this
        # one; reading the formatted stderr output exercises the actual
        # behavior instead.
        with patch.dict("os.environ", {**self.REQUIRED_ENV, "ENV": "dev"}):
            _AppConfig()
        stderr = capsys.readouterr().err
        assert "No .env file found" in stderr
        # The resolved path is absolute and ends at the package's sibling .env.
        # Assert the suffix only, not the parent directory name, so the test holds
        # regardless of where the app is installed (e.g. backend/ on the host vs
        # /app in the ci container image).
        assert re.search(r"/\.env, proceeding\b", stderr)

    def test_missing_laws_datastore_raises(
        self, no_env_file, silence_missing_env_warning
    ):
        env = {
            **self.REQUIRED_ENV,
            "VERTEX_AI_DATASTORE_OREGONLAWHELP": "store-1",
        }
        del env["VERTEX_AI_DATASTORE_LAWS"]
        with patch.dict("os.environ", env, clear=True):
            with pytest.raises(ValueError, match="VERTEX_AI_DATASTORE_LAWS"):
                _AppConfig()


@pytest.mark.parametrize(
    ("model_name", "temperature", "top_p", "thinking"),
    [
        ("gemini-2.5-pro", 0.1, 0.1, {"thinking_budget": -1}),
        ("gemini-helium", None, None, {"thinking_level": "medium"}),
    ],
)
def test_llm_is_built_with_pinned_values(
    model_name, temperature, top_p, thinking, caplog
):
    """Pin the LLM arguments that affect legal advice quality.

    Changing these accidentally could degrade the quality of legal guidance,
    so this test should break loudly. Built from a fixed env, not the local .env.
    """
    caplog.set_level(logging.CRITICAL, logger="tenantfirstaid.google_auth")
    env = {**TestAppConfig.REQUIRED_ENV, "MODEL_NAME": model_name}
    with (
        patch("tenantfirstaid.google_auth.Path.exists", return_value=False),
        patch.dict("os.environ", env, clear=True),
    ):
        config = _AppConfig()

    credentials = Credentials(token="test-token")
    with patch("tenantfirstaid.google_models.ChatGoogleGenerativeAI") as mock_llm:
        llm = config.MODEL.build_llm(
            credentials=credentials, project="test-project", location="us-central1"
        )

    assert llm is mock_llm.return_value
    kwargs = dict(mock_llm.call_args.kwargs)
    safety_settings = kwargs.pop("safety_settings")
    assert len(safety_settings) == 5
    # Compared whole, so one family's thinking argument cannot reach another's.
    assert kwargs == {
        "model": model_name,
        "max_tokens": 65535,
        "credentials": credentials,
        "project": "test-project",
        "location": "us-central1",
        "temperature": temperature,
        "top_p": top_p,
        "seed": 0,
        "include_thoughts": False,
        **thinking,
    }


class TestModelFamilyDispatch:
    """`MODEL_NAME` selects a family, and an unknown one must not run on 2.5's settings."""

    @pytest.fixture(autouse=True)
    def no_env_file(self, caplog):
        caplog.set_level(logging.CRITICAL, logger="tenantfirstaid.google_auth")
        with patch("tenantfirstaid.google_auth.Path.exists", return_value=False):
            yield

    @pytest.mark.parametrize("model_name", ["gemini-2.5-pro", "gemini-2.5-flash"])
    def test_gemini_25_names_resolve_to_the_25_family(self, model_name):
        with patch.dict("os.environ", {"MODEL_NAME": model_name}, clear=True):
            config = ModelConfig.from_env()
        assert isinstance(config, Gemini25ModelConfig)
        assert config.model_name == model_name
        assert config.thinking_budget == Gemini25ModelConfig.THINKING_BUDGET_DYNAMIC

    @pytest.mark.parametrize("model_name", ["gemini-helium", "gemini-helium-001"])
    def test_gemini_helium_names_resolve_to_the_helium_family(self, model_name):
        with patch.dict("os.environ", {"MODEL_NAME": model_name}, clear=True):
            config = ModelConfig.from_env()
        assert isinstance(config, GeminiHeliumModelConfig)
        assert config.model_name == model_name
        # Sampling is left to the model defaults; thinking is pinned to medium.
        assert config.temperature is None
        assert config.top_p is None
        assert config.thinking_level == "medium"
        assert not hasattr(config, "thinking_budget")

    @pytest.mark.parametrize(
        "model_name",
        [
            "gemini-3-pro",
            "gemini-2.0-flash",
            "gemini-4-hydrogen",
            "gemini-helium2",
            "gpt-4",
            "gemini",
        ],
    )
    def test_unimplemented_family_raises(self, model_name):
        # Refused rather than silently given another family's settings: other
        # families have different tuning knobs/defaults, so 2.5's
        # thinking_budget does not apply, and unsupported models should not
        # silently reuse Helium's settings either.
        with patch.dict("os.environ", {"MODEL_NAME": model_name}, clear=True):
            with pytest.raises(
                NotImplementedError, match="not a supported model family"
            ):
                ModelConfig.from_env()

    def test_missing_model_name_raises_value_error_not_notimplemented(self):
        # An unset variable is a configuration error, not an unsupported family.
        with patch.dict("os.environ", {}, clear=True):
            with pytest.raises(ValueError, match="MODEL_NAME"):
                ModelConfig.from_env()

    def test_surrounding_whitespace_is_stripped(self):
        """The same treatment GcpEnvironment.from_env gives its variables --
        otherwise a value like " gemini-2.5-pro" fails the prefix match below
        with a confusing "unsupported family" error instead of resolving.
        """
        with patch.dict("os.environ", {"MODEL_NAME": " gemini-2.5-pro\n"}, clear=True):
            config = ModelConfig.from_env()
        assert config.model_name == "gemini-2.5-pro"

    def test_whitespace_only_is_treated_as_unset(self):
        with patch.dict("os.environ", {"MODEL_NAME": "   "}, clear=True):
            with pytest.raises(ValueError, match="MODEL_NAME"):
                ModelConfig.from_env()
