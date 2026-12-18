# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

MCP server (Python, FastMCP v3) that lets LLM sessions upload recipes as Cookidoo custom recipes for a Thermomix (TM7 by default), plus editing and reading recipes. The German authoring guide ships with the server (tool docstrings, MCP prompt, resource, server instructions), so clients need no recipe rules in their own prompts. This fork defaults to loopback-only publication; public deployment is not recommended. `docs/plan-mcp-server-v1.md` is the running decision log - keep it updated when working on features.

## Commands

- `uv sync` - install dependencies (Python 3.12+, uv-managed)
- `uv run pytest` - full test suite; e2e tests auto-skip without real credentials in `.env`
- `uv run pytest tests/test_models.py -q` - single test file
- `uv run pytest -m e2e` - end-to-end tests against the live Cookidoo API (needs `.env`; explicitly opt in; uploads a test recipe and deletes it again)
- `uv run ruff check src tests` - lint
- `uv run cookidoo-mcp` - run the server (streamable HTTP on 127.0.0.1:8000/mcp; `MCP_TRANSPORT=stdio` for stdio)
- `docker compose up -d --build` - local container build and run
- CI runs native ARM64 and AMD64 build/start/MCP smoke tests, offline lint/tests and runtime dependency audit; no registry publishing. Build locally with `docker compose up -d --build`; run offline lint/tests and dependency audit locally.

## Architecture

All code lives in `src/cookidoo_mcp/`; each module has one job:

- `models.py` - pydantic models converting an LLM-authored recipe into the exact Cookidoo PATCH payload. The LLM supplies semantics only (step text, time_seconds, temperature, speed, reverse); the server renders the German settings notation ("3 Min./120°C/Linkslauf/Stufe 1") and computes TTS/INGREDIENT annotation character offsets itself. Never let a model produce offsets or notation text.
- `cookidoo_client.py` - the only Cookidoo coupling point. Login/read/delete/shopping list/calendar go through the released `cookidoo-api` library; creating and listing custom recipes use raw POST+PATCH/GET on the undocumented `created-recipes/{language}` endpoints (reusing the library session and bearer token), because the released library cannot create recipes from scratch. When upstream ships create/list (see miaucl/cookidoo-api PR #179), only this adapter changes.
- `guidance.py` - German authoring rules (RECIPE_GUIDE, SERVER_INSTRUCTIONS).
- `auth.py` - optional GitHub OAuth (FastMCP GitHubProvider, active only when GITHUB_CLIENT_ID is set) plus a mandatory allowlist middleware: the provider alone would accept any GitHub account. OAuth state persists in a file store under MCP_STATE_DIR; storage keys are hashed because CIMD client IDs are URLs and raw slashes break file paths.
- `server.py` - FastMCP wiring (six recipe tools, prompt, resource), lazy Cookidoo login with re-login on auth expiry, and explicit dual-stack socket binding (asyncio forces IPV6_V6ONLY, which would silently black-hole IPv4 behind Docker ip6tables DNAT).

Tests follow TDD: unit and integration tests run offline (fastmcp in-memory Client against the server instance, aioresponses for the raw HTTP layer); do not open the fastmcp Client inside pytest fixtures.

## Live-verified Cookidoo API facts

Hard-won by probing the real PATCH validation; do not regress these:

- TTS `data.speed` accepts numeric half steps `"0.5"`-`"10"` and `"soft"` (= Ruehrstufe). Every turbo spelling is rejected - turbo stays text-only in the notation.
- Temperature `{"value": "varoma", "unit": "C"}` is accepted.
- GET with Accept header `application/vnd.vorwerk.customer-recipe.full+json` returns the full view including annotations; the plain GET only returns the simplified schema.org read model. `GET /created-recipes/{lang}/device/recipes/{id}` is the device view (step `Type` `"CustomerAnnotations"` = guided step, `"CustomerText"` = degraded) and serves as the verification oracle for annotation persistence. Both verified live on cookidoo.de (e2e, 2026-07-20); the device view confirmed that our TTS annotations arrive as guided steps.
- Partial PATCH works: an image-only PATCH leaves name, steps and ingredients untouched (verified live on cookidoo.de). The create flow still sends the complete document; a failed PATCH there leaves an orphaned stub recipe, which the client cleans up best-effort.
- Recipe images use a 3-step flow (verified live end-to-end): signature from POST `created-recipes/{language}/image/signature`, multipart upload to Cloudinary `vorwerk-users-gc` (public api_key and upload preset, no secrets), then a partial PATCH of the `image` field. Cloudinary rejects images below 80x80 pixels (aws_rek moderation) and transcodes PNG uploads to jpg server-side.

## Deployment reality

Production (see README for the generic version): server container bound to localhost only, `cloudflared` tunnel container in front (public IPv4+IPv6 edge, auto TLS), GitHub OAuth with single-user allowlist, persistent state volume. claude.ai connectors connect from Anthropic infrastructure over IPv4 only and are strict about the OAuth discovery chain - the README troubleshooting knowledge (Tailscale Funnel TLS aborts, DS-Lite has no usable public IPv4) came from real debugging; do not recommend funnel setups for claude.ai.

## Constraints

- Cookidoo/Vorwerk offers no official API; everything can break when the backend changes. Keep the coupling inside `cookidoo_client.py`.
- Credentials and secrets only via env/`.env` (gitignored); nothing personal in the image or repo.

## Fork policy

No remote image URLs, no deletion/meal-plan/shopping-list MCP tools. Use image_base64 only. Keep the local port bound to loopback, preserve photos on updates, and ask for review before changes.
