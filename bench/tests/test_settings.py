from pathlib import Path

import pytest

from ssebench import paths, settings

VARIABLES = ("LITELLM_MASTER_KEY", "POSTGRES_PASSWORD", "LITELLM_PORT", "COMPOSE_PROJECT_NAME")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _ = (tmp_path / "pyproject.toml").write_text("[tool.ssebench]\n")
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def test_environment_wins_over_dotenv(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = (home / ".env").write_text("COMPOSE_PROJECT_NAME=from-file\n")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "from-env")

    assert settings.compose_project() == "from-env"


@pytest.mark.parametrize("port", ["http", "0", "70000"])
def test_rejects_bad_ports(home: Path, monkeypatch: pytest.MonkeyPatch, port: str) -> None:
    monkeypatch.setenv("LITELLM_PORT", port)

    with pytest.raises(settings.SettingError, match="LITELLM_PORT"):
        _ = settings.litellm_port()


def test_no_home_means_no_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path / "missing"))

    assert settings.dotenv() == {}
