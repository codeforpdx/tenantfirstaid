import ast
from pathlib import Path

import pytest

from tenantfirstaid import app_env
from tenantfirstaid.app_env import AppEnv
from tenantfirstaid.google_auth import load_env_file


@pytest.mark.parametrize("value", ["dev", "staging", "prod"])
def test_reads_each_value(value):
    assert AppEnv.from_env({"ENV": value}) == value


def test_unset_means_dev():
    assert AppEnv.from_env({}) is AppEnv.DEV


@pytest.mark.parametrize("value", ["", "production", "Prod"])
def test_rejects_other_values(value):
    with pytest.raises(ValueError, match="must be one of: dev, staging, prod"):
        AppEnv.from_env({"ENV": value})


def test_loading_the_environment_rejects_other_values(monkeypatch, tmp_path):
    monkeypatch.setattr("tenantfirstaid.google_auth._ENV_PATH", tmp_path / ".env")
    monkeypatch.setenv("ENV", "production")
    with pytest.raises(ValueError, match="'production'"):
        load_env_file()


def test_module_imports_nothing_from_the_project():
    # logger.py imports it, so a project import here could create a cycle.
    offenders = []
    for node in ast.walk(ast.parse(Path(app_env.__file__).read_text())):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
            offenders += [n for n in names if n.startswith("tenantfirstaid")]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level > 0 or module.startswith("tenantfirstaid"):
                offenders.append(module)
    assert not offenders
