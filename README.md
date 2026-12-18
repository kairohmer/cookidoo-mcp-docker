# Cookidoo MCP — local, recipe-focused fork

A private-account MCP bridge for creating and editing Thermomix TM7 recipes.
Based on [jsaedtler/cookidoo-mcp-docker](https://github.com/jsaedtler/cookidoo-mcp-docker)
(MIT). Uses the unofficial Cookidoo API; backend changes may break it.
It does not remotely operate the appliance.

## Tools

- `upload_recipe`: create a new recipe with structured ingredients and steps.
- `update_recipe`: edit an existing custom recipe in place. First read the
  recipe, transfer all desired fields, review the complete update, then submit.
  The update replaces ingredients/steps together and recalculates annotations.
  It leaves photo, visibility and metadata out of the PATCH.
  Live persistence of the new edit operation still needs verification.
- `update_recipe_hints`: replace only the hints. Pass the complete desired list.
- `update_recipe_steps`: replace only the steps. Pass the complete desired step
  list and the existing ingredients for annotation matching. Ingredient text
  and order must match the saved recipe. Review changes and read the recipe
  back after saving with either tool.
- `list_custom_recipes`, `get_custom_recipe`: read your recipes.
- `get_recipe_details`: read an official recipe.
- `set_recipe_image`: JPEG or PNG base64 only, at least 80×80, at most 10 MB.

No MCP deletion, shopping list or calendar tools are registered. Arbitrary image
URL downloads are disabled at both the MCP and client layers. The client still
uses Cookidoo and its Cloudinary upload service for photos. Never upload
a photo you do not have permission to use.

The recipe model accepts 1–20 servings; e.g. for 30 biscuits use 3 servings
and include "10 biscuits per serving" in the hints. Turbo and reverse have
limitations in the Cookidoo annotations; always review the settings on-device.

## Synology / Portainer

See [Portainer LAN deployment](docs/portainer-lan.md) for a dedicated LAN IP
(macvlan) or a NAS-IP bridge fallback with required bearer authentication.

## Local setup (recommended)

Requires Docker Compose and an active Cookidoo subscription.
Build from a reviewed commit of this fork; no credentials are needed to build.

```sh
cp .env.example .env
chmod 600 .env
# Edit .env locally and enter your Cookidoo account credentials.
docker compose up -d --build
```

By default the port is published on **127.0.0.1 only** and the container
does not run as root. The explicit unauthenticated HTTP setting inside Compose
is only for this protected loopback setup. Do not modify the port mapping to
make it available on a LAN or the internet without a secure authentication
boundary. Do not attach this container to untrusted Docker networks; no Docker
socket or NAS shares are needed.

For a separate trusted machine, use an SSH local port forward to your NAS
(e.g. `ssh -N -L 8000:127.0.0.1:8000 USER@NAS`) and connect the MCP client
to `http://127.0.0.1:8000/mcp`. Do not expose the SSH server solely for this purpose.
For direct local execution use `uv sync --locked` and
`MCP_TRANSPORT=stdio uv run --locked cookidoo-mcp`.

GitHub OAuth support from upstream is retained, but public exposure is not
recommended until the dependency audit and OAuth configuration have been
independently verified. Treat .env and OAuth state as secrets; never commit them.
An MCP client should show every complete recipe change for explicit approval.

## Local builds and checks

This fork has no publishing workflows. Its native ARM64 and AMD64 CI smoke tests build the
image locally, start Compose with blank credentials, verify MCP initialization
and tool discovery, print server logs, and remove local containers/images.
CI also runs lint, offline tests and a runtime dependency audit. Docker Compose builds
the application image locally on the host's architecture (amd64 or arm64);
no application image is pulled from or pushed to either owner's registry.
The Dockerfile still obtains its public base images and dependencies.

Run the offline checks locally before deploying:
```sh
uv sync --locked
uv run --locked ruff check src tests
uv run --locked pytest -q -m 'not e2e'
uv export --locked --no-dev --no-emit-project --no-hashes > requirements-audit.txt
uvx pip-audit==2.9.0 --no-deps --disable-pip -r requirements-audit.txt
```

Optional live e2e tests require your credentials and an explicit
`uv run --locked pytest -m e2e`. They create and clean up disposable test recipes.
Never run them automatically against an account.
