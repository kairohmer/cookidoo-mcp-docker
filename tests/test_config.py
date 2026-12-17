"""Tests for cookidoo_mcp.config and cookidoo_mcp.guidance."""

import dataclasses

import pytest

from cookidoo_mcp import config, guidance

ENV_VARS = [
    "COOKIDOO_EMAIL",
    "COOKIDOO_PASSWORD",
    "COOKIDOO_COUNTRY",
    "COOKIDOO_LANGUAGE",
    "THERMOMIX_MODEL",
    "MCP_TRANSPORT",
    "MCP_HOST",
    "MCP_PORT",
    "MCP_SSL_CERTFILE",
    "MCP_SSL_KEYFILE",
    "GITHUB_CLIENT_ID",
    "GITHUB_CLIENT_SECRET",
    "MCP_BASE_URL",
    "ALLOWED_GITHUB_USERS",
    "MCP_JWT_SIGNING_KEY",
    "MCP_STATE_DIR",
    "MCP_ALLOW_UNAUTHENTICATED_HTTP",
    "MCP_LAN_TOKEN_SHA256",
]

GITHUB_ENV = {
    "GITHUB_CLIENT_ID": "id123",
    "GITHUB_CLIENT_SECRET": "secret456",
    "MCP_BASE_URL": "https://home.example.com:8443",
    "ALLOWED_GITHUB_USERS": "Alice, bob",
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Remove all relevant env vars and disable .env loading."""
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config, "load_dotenv", lambda: False)


def test_defaults():
    settings = config.load_settings()
    assert settings.email == ""
    assert settings.password == ""
    assert settings.country == "de"
    assert settings.language == "de-DE"
    assert settings.thermomix_model == "TM7"
    assert settings.transport == "http"
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.ssl_certfile is None
    assert settings.ssl_keyfile is None


def test_ssl_settings(monkeypatch):
    monkeypatch.setenv("MCP_SSL_CERTFILE", "/ssl/fullchain.pem")
    monkeypatch.setenv("MCP_SSL_KEYFILE", "/ssl/privkey.pem")
    settings = config.load_settings()
    assert settings.ssl_certfile == "/ssl/fullchain.pem"
    assert settings.ssl_keyfile == "/ssl/privkey.pem"


def test_ssl_certfile_without_keyfile_raises(monkeypatch):
    monkeypatch.setenv("MCP_SSL_CERTFILE", "/ssl/fullchain.pem")
    with pytest.raises(ValueError):
        config.load_settings()


def test_state_dir(monkeypatch):
    assert config.load_settings().state_dir is None
    monkeypatch.setenv("MCP_STATE_DIR", "/state")
    assert config.load_settings().state_dir == "/state"


def test_github_auth_disabled_by_default():
    settings = config.load_settings()
    assert settings.github_client_id is None
    assert settings.github_client_secret is None
    assert settings.base_url is None
    assert settings.allowed_github_users == frozenset()
    assert settings.jwt_signing_key is None


def test_github_auth_settings(monkeypatch):
    for key, value in GITHUB_ENV.items():
        monkeypatch.setenv(key, value)
    settings = config.load_settings()
    assert settings.github_client_id == "id123"
    assert settings.github_client_secret == "secret456"
    assert settings.base_url == "https://home.example.com:8443"
    assert settings.allowed_github_users == frozenset({"alice", "bob"})


def test_partial_github_config_raises(monkeypatch):
    monkeypatch.setenv("GITHUB_CLIENT_ID", "id123")
    with pytest.raises(ValueError):
        config.load_settings()


def test_github_config_without_allowlist_raises(monkeypatch):
    for key, value in GITHUB_ENV.items():
        if key != "ALLOWED_GITHUB_USERS":
            monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        config.load_settings()


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("COOKIDOO_EMAIL", "user@example.com")
    monkeypatch.setenv("COOKIDOO_PASSWORD", "secret")
    monkeypatch.setenv("COOKIDOO_COUNTRY", "at")
    monkeypatch.setenv("COOKIDOO_LANGUAGE", "de-AT")
    monkeypatch.setenv("THERMOMIX_MODEL", "TM6")
    monkeypatch.setenv("MCP_TRANSPORT", "stdio")
    monkeypatch.setenv("MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("MCP_PORT", "9000")
    settings = config.load_settings()
    assert settings.email == "user@example.com"
    assert settings.password == "secret"
    assert settings.country == "at"
    assert settings.language == "de-AT"
    assert settings.thermomix_model == "TM6"
    assert settings.transport == "stdio"
    assert settings.host == "0.0.0.0"
    assert settings.port == 9000


def test_invalid_transport_raises(monkeypatch):
    monkeypatch.setenv("MCP_TRANSPORT", "carrier-pigeon")
    with pytest.raises(ValueError):
        config.load_settings()


def test_settings_is_frozen():
    settings = config.load_settings()
    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.port = 1234


def test_guidance_constants():
    assert isinstance(guidance.RECIPE_GUIDE, str)
    assert isinstance(guidance.SERVER_INSTRUCTIONS, str)
    assert guidance.RECIPE_GUIDE
    assert guidance.SERVER_INSTRUCTIONS
    assert "Mixtopf" in guidance.RECIPE_GUIDE
    assert "Stufe" in guidance.RECIPE_GUIDE


def test_non_loopback_requires_explicit_auth(monkeypatch):
    monkeypatch.setenv("MCP_HOST", "::")
    with pytest.raises(ValueError, match="requires OAuth"):
        config.load_settings().validate_http_binding()
    monkeypatch.setenv("MCP_ALLOW_UNAUTHENTICATED_HTTP", "true")
    config.load_settings().validate_http_binding()


def test_oauth_non_loopback_allowed(monkeypatch):
    for key, value in GITHUB_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("MCP_HOST", "::")
    config.load_settings().validate_http_binding()

def test_lan_token_allows_non_loopback(monkeypatch):
    monkeypatch.setenv("MCP_HOST", "::")
    monkeypatch.setenv("MCP_LAN_TOKEN_SHA256", "a" * 64)
    settings = config.load_settings()
    assert settings.lan_token_sha256 == "a" * 64
    settings.validate_http_binding()


def test_invalid_lan_token_digest_rejected(monkeypatch):
    monkeypatch.setenv("MCP_LAN_TOKEN_SHA256", "plaintext")
    with pytest.raises(ValueError, match="SHA-256"):
        config.load_settings()


def test_lan_token_and_github_oauth_mutually_exclusive(monkeypatch):
    for key, value in GITHUB_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("MCP_LAN_TOKEN_SHA256", "a" * 64)
    with pytest.raises(ValueError, match="cannot be combined"):
        config.load_settings()
