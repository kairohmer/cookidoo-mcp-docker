# Synology / Portainer LAN test

The repository includes both a dedicated-IP macvlan stack
(`docker-compose.portainer.yml`) and a simpler NAS-IP stack
(`docker-compose.portainer-bridge.yml`). Use the normal Dockerfile in the
repository (no application image registry needed).

## Portainer deployment

In the local Docker Standalone environment on the Synology, open Stacks >
Add stack > Git repository:

- Name: `cookidoo-mcp`
- Repository URL: `https://github.com/kairohmer/cookidoo-mcp-docker.git`
- Reference: `refs/heads/feature/secure-cookidoo-mcp` until the PR is merged
- Compose path: choose one of the files above
- Leave auto updates off until the first manual test passes. Do not select
  registry repull or skip TLS verification.

Git deployment clones the entire source tree, including Dockerfile, Python
sources and uv.lock. If your Portainer manages a remote Agent environment,
its Compose build support may be limited: build on the NAS from a reviewed
checkout using SSH instead, without publishing an image.

## Authentication and credentials

Make a high-entropy token and its SHA-256 digest on your own computer, e.g.:

```sh
python3 -c 'import secrets,hashlib; t=secrets.token_hex(32); print("Client token:",t); print("Server digest:",hashlib.sha256(t.encode()).hexdigest())'
```

Save the client token privately and set **only the digest** in Portainer's
environment variables as `MCP_LAN_TOKEN_SHA256`. Use the client token in the
HTTP `Authorization: Bearer ...` header. The app rejects missing or wrong
tokens. Do not commit credentials or tokens, and do not send them in chat.
Keep Cookidoo credentials blank for startup / tool discovery. Then set
`COOKIDOO_EMAIL` and `COOKIDOO_PASSWORD` locally in Portainer and redeploy
when ready for live testing.

Plain HTTP is intended only for a trusted private LAN test; bearer tokens
are not encrypted in transit. Do not forward the port from the FRITZ!Box
or expose it publicly. For remote access, plan an authenticated HTTPS or
VPN setup separately. Keep Portainer access restricted.

## Dedicated IP (macvlan)

The standard Docker macvlan driver uses Docker IPAM, not FRITZ!Box DHCP.
Do not pick an address inside the DHCP pool unless the router has explicitly
excluded/reserved it for this device and you have verified it is unused.
Check the FRITZ!Box IPv4 settings and connected devices first.

Portainer environment variables:
- `MCP_LAN_PARENT`: real or virtual Synology LAN interface (check via
  `ip route get 192.168.178.1`; use the value after `dev`).
- `MCP_LAN_IP`: verified unused address outside DHCP pool.
- `MCP_LAN_SUBNET`: defaults to `192.168.178.0/24`.
- `MCP_LAN_GATEWAY`: defaults to `192.168.178.1`.
- `MCP_LAN_DNS`: defaults to `192.168.178.1`; choose a resolver reachable
  from the container if the router is not a DNS resolver or uses a NAS-local
  resolver. Macvlan containers normally cannot reach their host directly.
- `MCP_LAN_TOKEN_SHA256`: required.

No port is published on the NAS. Connect to `http://<MCP_LAN_IP>:8000/mcp`
from a different trusted LAN device. Synology networking (bond / Open
vSwitch) may require a particular parent interface; do not modify it blindly.

## NAS-IP fallback (bridge)

Use `docker-compose.portainer-bridge.yml` instead, with:
- `MCP_NAS_IP`: NAS LAN IP (binds only on this address).
- `MCP_NAS_PORT`: defaults to `8765`, change if in use.
- `MCP_LAN_TOKEN_SHA256`: required.

Connect to `http://<MCP_NAS_IP>:8765/mcp`. The bridge version needs no
extra IP and can be used without creating a dedicated LAN network.

## First test

From a trusted client that supports HTTP bearer headers, initialize the MCP
connection, verify that the eight recipe tools include `update_recipe_hints`
and `update_recipe_steps`, and inspect the container logs in Portainer. We do not authenticate to Cookidoo until a recipe tool is called.
The CI script `scripts/smoke_mcp_http.py` supports a custom
`MCP_SMOKE_URL` and `MCP_SMOKE_TOKEN` in the local environment for the
same checks. It does not call any recipe tools.

CI verifies the Compose syntax and the actual authenticated HTTP endpoint
in a bridge test; only the real Synology can verify its physical macvlan
connectivity.

## If Cookidoo accepts POST but rejects PATCH with HTTP 400

The updated model computes `cookTime = totalTime - prepTime` and omits the
read-side `missedUsages` field. If uploads still fail, open the running
container's Console in Portainer (use `/bin/sh`) and run:

```sh
/app/.venv/bin/python -m cookidoo_mcp.diagnose_upload --confirm
```

This opt-in live test creates one uniquely named disposable recipe. It tries
the full payload, a minimal payload, a plain-text instruction payload, and
finally a name-only PATCH, stopping at the first successful response or any
non-400 error. It attempts cleanup even if a PATCH raises an exception. Only
the new test recipe is targeted, no device is started, and no credentials
or raw response body are printed. If cleanup fails, remove the named test
recipe manually in Cookidoo. This diagnostic is not exposed as an MCP tool
and is not executed against a live account by CI.

Live field probes on the Synology confirmed that ingredients, instructions,
tools, yield, the three time fields together, and hints each accept a separate
PATCH. Creation therefore writes these six groups in order, eight seconds apart,
without removing structured annotations. This is slower (about 50 seconds).
If the production upload needs verification, run the disposable test instead:

```sh
/app/.venv/bin/python -m cookidoo_mcp.diagnose_upload --confirm --split
```

This checks whether ingredient text, a manual step, hints and the structured
TTS annotation survive the sequence, then removes only its own test recipe.
For an existing recipe, use `update_recipe_hints` to send only `hints` or
`update_recipe_steps` to send only `instructions`. Read the recipe after
the write and compare it with the original. The full `update_recipe` path
still sends one combined request.

## Structured ingredient amounts and TM7 weighing

A live comparison on the TM7 confirmed that a nested `VOLUME` annotation
with `amount: 150`, `unit: "gram"`, and `unitText: "g"` in an ingredient
description is accepted and returned unchanged by Cookidoo. However, the
device endpoint returned only `CustomerAnnotations` with
`IngredientNotation: "150 g Wasser"`. A separately created, linked ingredient
in the official web editor produced the same device annotation type and
neither test triggered the green target-weight confirmation.

New uploads now preserve a structured amount for positive whole-gram
quantities of up to four digits. Uncertain amounts (ranges, fractions,
other units, and explicitly optional quantities) remain text. This does
not add heating, motor commands, or promise automatic weighing confirmation.
The split diagnostic also checks `readback_VOLUME`. The steps-only tool
preserves supported structured weights already present in the recipe and verifies
that the supplied ingredient text matches the saved recipe before sending instructions.
The full update tool keeps its previous annotation format.
