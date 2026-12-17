#!/usr/bin/env bash
# Installazione su un VPS Ubuntu/Debian appena creato. Eseguire come root:
#   curl -fsSL https://raw.githubusercontent.com/bfenterprise/crawling/claude/project-thread-4odg2y/deploy/install.sh | bash
# (se il repo è privato: clonalo a mano e lancia  bash deploy/install.sh  dalla cartella)
set -euo pipefail
APP_DIR=${APP_DIR:-/opt/seo-crawler}
REPO=${REPO:-https://github.com/bfenterprise/crawling.git}
BRANCH=${BRANCH:-claude/project-thread-4odg2y}

if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sh
fi
if [ ! -d "$APP_DIR/.git" ]; then
  if [ -f "./docker-compose.prod.yml" ]; then APP_DIR=$(pwd); else git clone -b "$BRANCH" "$REPO" "$APP_DIR"; fi
fi
cd "$APP_DIR"

if [ ! -f .env ]; then
  read -rp "Dominio (es. crawler.agenzia.it): " DOMAIN </dev/tty
  read -rp "Utente admin [admin]: " ADMIN_USERNAME </dev/tty
  read -rsp "Password admin (min 10 caratteri): " ADMIN_PASSWORD </dev/tty; echo
  cp .env.example .env
  sed -i "s|^ADMIN_USERNAME=.*|ADMIN_USERNAME=${ADMIN_USERNAME:-admin}|" .env
  sed -i "s|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=${ADMIN_PASSWORD}|" .env
  sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(openssl rand -base64 48 | tr -d '\n/+=')|" .env
  sed -i "s|^SECURE_COOKIES=.*|SECURE_COOKIES=true|" .env
  echo "DOMAIN=${DOMAIN}" >> .env
  chmod 600 .env
fi

docker compose -f docker-compose.prod.yml up -d --build
echo "Fatto. Apri https://$(grep ^DOMAIN= .env | cut -d= -f2) (il certificato HTTPS arriva in circa un minuto)."
