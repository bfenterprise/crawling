"""Configurazione letta dalle variabili d'ambiente."""
from __future__ import annotations

import os
import secrets
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "si", "sì", "on"}


class Settings:
    def __init__(self) -> None:
        self.data_dir = Path(os.getenv("DATA_DIR", "./data")).resolve()
        self.database_url = os.getenv("DATABASE_URL", f"sqlite:///{self.data_dir / 'crawler.db'}")
        self.exports_dir = self.data_dir / "exports"
        self.secret_key = os.getenv("SECRET_KEY") or secrets.token_urlsafe(32)
        self.admin_username = os.getenv("ADMIN_USERNAME", "admin")
        self.admin_password = os.getenv("ADMIN_PASSWORD", "")
        self.max_pages_limit = int(os.getenv("MAX_PAGES_LIMIT", "50000"))
        self.max_concurrent_crawls = int(os.getenv("MAX_CONCURRENT_CRAWLS", "2"))
        # Blocca la scansione di IP privati/locali (protezione SSRF). Disattivare
        # per scansionare ambienti di staging in rete interna.
        self.allow_private_networks = _bool("ALLOW_PRIVATE_NETWORKS", False)
        self.secure_cookies = _bool("SECURE_COOKIES", False)
        self.default_user_agent = os.getenv(
            "DEFAULT_USER_AGENT",
            "Mozilla/5.0 (compatible; AgencySEOCrawler/1.0; +https://example.com/bot)",
        )
        self.chromium_executable = os.getenv("CHROMIUM_EXECUTABLE") or None
        # Canale del browser per il rendering JS: "msedge" o "chrome" usano il browser
        # già installato sul computer (app desktop per Windows).
        self.browser_channel = os.getenv("BROWSER_CHANNEL") or None
        # App desktop: un solo utente locale, nessun login.
        self.desktop_mode = _bool("DESKTOP_MODE", False)
        self.title_max_length = int(os.getenv("TITLE_MAX_LENGTH", "60"))
        self.description_max_length = int(os.getenv("DESCRIPTION_MAX_LENGTH", "155"))

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)


settings = Settings()
