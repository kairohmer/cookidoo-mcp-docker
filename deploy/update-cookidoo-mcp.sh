#!/usr/bin/env bash
# Build the reviewed checkout locally; never silently pull the upstream image.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
docker compose build
docker compose up -d --no-build
