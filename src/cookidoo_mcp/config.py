"""Server configuration loaded from environment variables and .env files."""

import os
import re
from dataclasses import dataclass

from dotenv import load_dotenv

ALLOWED_TRANSPORTS = ("http", "stdio")


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the Cookidoo MCP server."""

    email: str
    password: str
    country: str
    language: str
    thermomix_model: str
    transport: str
    host: str
    port: int
    ssl_certfile: str | None
    ssl_keyfile: str | None
    github_client_id: str | None
    github_client_secret: str | None
    base_url: str | None
    allowed_github_users: frozenset[str]
    jwt_signing_key: str | None
    state_dir: str | None
    allow_unauthenticated_http: bool = False
    lan_token_sha256: str | None = None

    def validate_http_binding(self) -> None:
        if (
            self.transport == "http"
            and self.host not in ("127.0.0.1", "::1", "localhost")
            and not self.github_client_id
            and not self.lan_token_sha256
            and not self.allow_unauthenticated_http
        ):
            raise ValueError(
                "Non-loopback HTTP requires OAuth, a LAN token or explicit "
                "MCP_ALLOW_UNAUTHENTICATED_HTTP=true behind a private local boundary"
            )


def load_settings() -> Settings:
    """Load settings from a .env file (if present) and environment variables.

    Missing credentials do not raise here; the Cookidoo client raises at
    login time instead.
    """
    load_dotenv()
    transport = os.getenv("MCP_TRANSPORT", "http")
    if transport not in ALLOWED_TRANSPORTS:
        raise ValueError(
            f"MCP_TRANSPORT must be one of {ALLOWED_TRANSPORTS}, got {transport!r}"
        )
    ssl_certfile = os.getenv("MCP_SSL_CERTFILE") or None
    ssl_keyfile = os.getenv("MCP_SSL_KEYFILE") or None
    if bool(ssl_certfile) != bool(ssl_keyfile):
        raise ValueError("MCP_SSL_CERTFILE and MCP_SSL_KEYFILE must be set together")
    github_client_id = os.getenv("GITHUB_CLIENT_ID") or None
    github_client_secret = os.getenv("GITHUB_CLIENT_SECRET") or None
    base_url = os.getenv("MCP_BASE_URL") or None
    allowed_github_users = frozenset(
        user.strip().lower()
        for user in os.getenv("ALLOWED_GITHUB_USERS", "").split(",")
        if user.strip()
    )
    github_values = (github_client_id, github_client_secret, base_url)
    if any(github_values) and not all(github_values):
        raise ValueError(
            "GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET and MCP_BASE_URL must be set together"
        )
    if all(github_values) and not allowed_github_users:
        # Without an allowlist any GitHub account could authorize.
        raise ValueError("ALLOWED_GITHUB_USERS must not be empty when GitHub auth is enabled")
    lan_token_sha256 = os.getenv("MCP_LAN_TOKEN_SHA256") or None
    if lan_token_sha256 and not re.fullmatch(r"[0-9a-f]{64}", lan_token_sha256):
        raise ValueError("MCP_LAN_TOKEN_SHA256 must be a lowercase SHA-256 hex digest")
    if lan_token_sha256 and any(github_values):
        raise ValueError("LAN token auth and GitHub OAuth cannot be combined")
    return Settings(
        email=os.getenv("COOKIDOO_EMAIL", ""),
        password=os.getenv("COOKIDOO_PASSWORD", ""),
        country=os.getenv("COOKIDOO_COUNTRY", "de"),
        language=os.getenv("COOKIDOO_LANGUAGE", "de-DE"),
        thermomix_model=os.getenv("THERMOMIX_MODEL", "TM7"),
        transport=transport,
        host=os.getenv("MCP_HOST", "127.0.0.1"),
        port=int(os.getenv("MCP_PORT", "8000")),
        ssl_certfile=ssl_certfile,
        ssl_keyfile=ssl_keyfile,
        github_client_id=github_client_id,
        github_client_secret=github_client_secret,
        base_url=base_url,
        allowed_github_users=allowed_github_users,
        jwt_signing_key=os.getenv("MCP_JWT_SIGNING_KEY") or None,
        state_dir=os.getenv("MCP_STATE_DIR") or None,
        lan_token_sha256=lan_token_sha256,
        allow_unauthenticated_http=(
            os.getenv("MCP_ALLOW_UNAUTHENTICATED_HTTP", "").lower() == "true"
        ),
    )
