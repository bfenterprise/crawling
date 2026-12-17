"""Avvio dell'app desktop: server locale + apertura del browser.

Usato come punto di ingresso dell'eseguibile Windows (PyInstaller).
"""
from __future__ import annotations

import os
import secrets
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "SEO Crawler"
DEFAULT_PORT = 8765


def _data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    path = Path(base) / "SEOCrawler"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _secret(data_dir: Path) -> str:
    key_file = data_dir / "secret.key"
    if not key_file.exists():
        key_file.write_text(secrets.token_urlsafe(48), encoding="utf-8")
    return key_file.read_text(encoding="utf-8").strip()


def _already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1) as r:
            return b'"ok"' in r.read()
    except Exception:
        return False


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _open_when_ready(url: str, port: int) -> None:
    for _ in range(120):
        if _already_running(port):
            webbrowser.open(url)
            return
        time.sleep(0.5)


def main() -> None:
    open_browser = "--no-browser" not in sys.argv
    port = int(os.environ.get("PORT", DEFAULT_PORT))
    url = f"http://127.0.0.1:{port}/"

    if _already_running(port):
        # doppio clic con l'app già aperta: riapriamo solo il browser
        if open_browser:
            webbrowser.open(url)
        return
    if not _port_free(port):
        port = _free_port()
        url = f"http://127.0.0.1:{port}/"

    data_dir = _data_dir()
    os.environ.setdefault("DATA_DIR", str(data_dir))
    os.environ.setdefault("DESKTOP_MODE", "true")
    os.environ.setdefault("ALLOW_PRIVATE_NETWORKS", "true")
    os.environ.setdefault("SECRET_KEY", _secret(data_dir))
    if sys.platform == "win32":
        os.environ.setdefault("BROWSER_CHANNEL", "msedge")

    import uvicorn

    from app.main import app

    print("=" * 60)
    print(f"  {APP_NAME} è in esecuzione: {url}")
    print(f"  Dati salvati in: {data_dir}")
    print("  Per chiudere l'app chiudi questa finestra.")
    print("=" * 60, flush=True)

    if open_browser:
        threading.Thread(target=_open_when_ready, args=(url, port), daemon=True).start()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", workers=1)
    uvicorn.Server(config).run()


if __name__ == "__main__":
    main()
