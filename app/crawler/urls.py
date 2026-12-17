"""Normalizzazione degli URL e regole interno/esterno."""
from __future__ import annotations

from urllib.parse import quote, urljoin, urlsplit, urlunsplit

_SKIP_SCHEMES = ("javascript:", "mailto:", "tel:", "data:", "sms:", "ftp:", "file:", "about:", "#")
_SAFE_PATH = "/%:@!$&'()*+,;=-._~"
_SAFE_QUERY = "/?%:@!$&'()*+,;=-._~"


def normalize_url(url: str | None, base: str | None = None) -> str | None:
    """Rende assoluto e canonico un URL. Restituisce None se non è http(s)."""
    if not url:
        return None
    url = url.strip()
    if not url or url.lower().startswith(_SKIP_SCHEMES):
        return None
    try:
        if base:
            url = urljoin(base, url)
        parts = urlsplit(url)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    netloc = host
    if ":" in host and not host.startswith("["):  # IPv6
        netloc = f"[{host}]"
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{netloc}:{port}"
    path = quote(parts.path or "/", safe=_SAFE_PATH)
    query = quote(parts.query, safe=_SAFE_QUERY)
    return urlunsplit((scheme, netloc, path, query, ""))


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def strip_www(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


class Scope:
    """Decide quali host sono considerati interni al sito."""

    def __init__(self, start_url: str, include_subdomains: bool = False) -> None:
        self.include_subdomains = include_subdomains
        self.hosts: set[str] = set()
        self.root = strip_www(host_of(start_url))
        self.add_host(host_of(start_url))

    def add_host(self, host: str) -> None:
        host = host.lower()
        self.hosts.add(host)
        bare = strip_www(host)
        self.hosts.add(bare)
        self.hosts.add("www." + bare)

    def is_internal(self, url: str) -> bool:
        host = host_of(url)
        if host in self.hosts:
            return True
        if self.include_subdomains:
            return host == self.root or host.endswith("." + self.root)
        return False
