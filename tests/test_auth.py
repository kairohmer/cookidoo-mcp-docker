"""Tests for the GitHub OAuth wiring and the user allowlist middleware."""

import dataclasses
import hashlib

import pytest
from mcp.shared.exceptions import McpError

from cookidoo_mcp import auth as auth_module
from cookidoo_mcp.auth import GitHubUserAllowlist, build_auth
from cookidoo_mcp.config import load_settings


class FakeToken:
    def __init__(self, login):
        self.claims = {"login": login} if login else {}


def make_settings(**overrides):
    settings = load_settings()
    return dataclasses.replace(settings, **overrides)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    import os

    import cookidoo_mcp.config as config

    prefixes = ("COOKIDOO_", "MCP_", "GITHUB_", "THERMOMIX_", "ALLOWED_")
    for var in list(os.environ):
        if var.startswith(prefixes):
            monkeypatch.delenv(var)
    monkeypatch.setattr(config, "load_dotenv", lambda: False)


def test_build_auth_disabled_without_config():
    assert build_auth(make_settings()) is None


def test_build_auth_returns_provider():
    settings = make_settings(
        github_client_id="id123",
        github_client_secret="secret456",
        base_url="https://home.example.com:8443",
        allowed_github_users=frozenset({"alice"}),
    )
    provider = build_auth(settings)
    assert provider is not None


def test_client_storage_none_without_state_dir():
    assert auth_module.build_client_storage(make_settings()) is None


def test_client_storage_uses_file_store(tmp_path):
    # Client registrations must survive container restarts; an in-memory
    # registry would break connected clients on every restart.
    from key_value.aio.stores.filetree import FileTreeStore

    settings = make_settings(state_dir=str(tmp_path))
    assert isinstance(auth_module.build_client_storage(settings), FileTreeStore)


async def test_client_storage_handles_url_keys(tmp_path):
    # CIMD client IDs are URLs; the raw key must not be used as a file
    # path (slashes created missing directories and a 500 on /authorize).
    store = auth_module.build_client_storage(make_settings(state_dir=str(tmp_path)))
    key = "https://claude.ai/oauth/mcp-oauth-client-metadata"
    await store.put(key, {"client_name": "Claude"}, collection="mcp-oauth-proxy-clients")
    value = await store.get(key, collection="mcp-oauth-proxy-clients")
    assert value == {"client_name": "Claude"}


async def _call(middleware, monkeypatch, login):
    monkeypatch.setattr(auth_module, "get_access_token", lambda: FakeToken(login))
    calls = []

    async def call_next(context):
        calls.append(context)
        return "ok"

    result = await middleware.on_request(None, call_next)
    return result, calls


async def test_allowed_user_passes(monkeypatch):
    middleware = GitHubUserAllowlist(frozenset({"alice"}))
    result, calls = await _call(middleware, monkeypatch, "Alice")
    assert result == "ok"
    assert len(calls) == 1


async def test_unknown_user_rejected(monkeypatch):
    middleware = GitHubUserAllowlist(frozenset({"alice"}))
    with pytest.raises(McpError):
        await _call(middleware, monkeypatch, "mallory")


async def test_missing_token_rejected(monkeypatch):
    middleware = GitHubUserAllowlist(frozenset({"alice"}))
    monkeypatch.setattr(auth_module, "get_access_token", lambda: None)

    async def call_next(context):
        return "ok"

    with pytest.raises(McpError):
        await middleware.on_request(None, call_next)

async def test_lan_token_verifies_only_correct_token():
    token = "local-test-token"
    digest = hashlib.sha256(token.encode()).hexdigest()
    provider = build_auth(make_settings(lan_token_sha256=digest))
    assert (await provider.verify_token(token)).client_id == "lan-client"
    assert await provider.verify_token("incorrect") is None
