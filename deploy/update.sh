#!/usr/bin/env bash
# Aggiorna l'app all'ultima versione del branch e la riavvia.
set -euo pipefail
cd "$(dirname "$0")/.."
git pull --ff-only
docker compose -f docker-compose.prod.yml up -d --build
docker image prune -f >/dev/null
