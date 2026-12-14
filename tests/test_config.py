"""Environment loading: the live API key aliases."""

from __future__ import annotations

import pytest

from app.config import ConfigError, load_settings


@pytest.fixture(autouse=True)
def no_dotenv(monkeypatch):
    monkeypatch.setattr("app.config.load_dotenv", lambda *args, **kwargs: None)


def test_cg_pro_key_is_accepted(monkeypatch):
    monkeypatch.setenv("CG_API_KEY", "")
    monkeypatch.setenv("COINGECKO_API_KEY", "")
    monkeypatch.setenv("CG_PRO_KEY", "alias-key")
    monkeypatch.setenv("DEMO_MODE", "0")

    settings = load_settings(require_key=True)

    assert settings.api_key == "alias-key"


def test_missing_key_still_raises(monkeypatch):
    monkeypatch.setenv("CG_API_KEY", "")
    monkeypatch.setenv("COINGECKO_API_KEY", "")
    monkeypatch.setenv("CG_PRO_KEY", "")
    monkeypatch.setenv("DEMO_MODE", "0")

    with pytest.raises(ConfigError):
        load_settings(require_key=True)
