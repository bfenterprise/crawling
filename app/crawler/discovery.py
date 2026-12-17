"""robots.txt e sitemap.xml."""
from __future__ import annotations

import gzip
import io
import logging
from dataclasses import dataclass, field

import httpx
from lxml import etree
from protego import Protego

from .urls import normalize_url

log = logging.getLogger(__name__)

MAX_SITEMAP_FILES = 500
MAX_SITEMAP_BYTES = 50 * 1024 * 1024  # 50 MB non compressi, limite del protocollo


@dataclass
class RobotsInfo:
    url: str
    status: int | None
    parser: Protego | None
    sitemaps: list[str] = field(default_factory=list)

    def allowed(self, url: str, user_agent: str) -> bool:
        if self.parser is None:
            return True
        return self.parser.can_fetch(url, user_agent)


async def fetch_robots(client: httpx.AsyncClient, origin: str) -> RobotsInfo:
    robots_url = origin.rstrip("/") + "/robots.txt"
    try:
        resp = await client.get(robots_url, follow_redirects=True)
    except httpx.HTTPError as exc:
        log.warning("robots.txt non raggiungibile %s: %s", robots_url, exc)
        return RobotsInfo(robots_url, None, None)
    if resp.status_code != 200:
        # 4xx: nessuna restrizione; 5xx: per prudenza consideriamo nessuna restrizione
        return RobotsInfo(robots_url, resp.status_code, None)
    text = resp.text[:500_000]
    parser = Protego.parse(text)
    sitemaps = [s for s in (normalize_url(u) for u in parser.sitemaps) if s]
    return RobotsInfo(robots_url, resp.status_code, parser, sitemaps)


def _maybe_gunzip(content: bytes) -> bytes:
    if content[:2] == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(content)) as fh:
            return fh.read(MAX_SITEMAP_BYTES + 1)
    return content


def parse_sitemap(content: bytes) -> tuple[list[str], list[str]]:
    """Restituisce (url delle pagine, url di sitemap figlie)."""
    content = _maybe_gunzip(content)[:MAX_SITEMAP_BYTES]
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True, huge_tree=True)
    try:
        root = etree.fromstring(content, parser=parser)
    except etree.XMLSyntaxError:
        return [], []
    if root is None:
        return [], []
    pages: list[str] = []
    children: list[str] = []
    tag = etree.QName(root).localname.lower() if isinstance(root.tag, str) else ""
    for loc in root.iter("{*}loc"):
        if not loc.text:
            continue
        parent = loc.getparent()
        parent_tag = etree.QName(parent).localname.lower() if parent is not None else ""
        url = normalize_url(loc.text.strip())
        if not url:
            continue
        if tag == "sitemapindex" or parent_tag == "sitemap":
            children.append(url)
        elif parent_tag == "url":
            pages.append(url)
    return pages, children


async def collect_sitemap_urls(
    client: httpx.AsyncClient, sitemap_urls: list[str], is_internal, stop_event=None
) -> tuple[set[str], list[str]]:
    """Scarica ricorsivamente le sitemap. Restituisce (URL interne trovate, sitemap lette)."""
    found: set[str] = set()
    seen: set[str] = set()
    queue = list(dict.fromkeys(sitemap_urls))
    read: list[str] = []
    while queue and len(seen) < MAX_SITEMAP_FILES:
        if stop_event is not None and stop_event.is_set():
            break
        sm_url = queue.pop(0)
        if sm_url in seen:
            continue
        seen.add(sm_url)
        try:
            resp = await client.get(sm_url, follow_redirects=True)
        except httpx.HTTPError as exc:
            log.info("Sitemap non raggiungibile %s: %s", sm_url, exc)
            continue
        if resp.status_code != 200:
            continue
        pages, children = parse_sitemap(resp.content)
        if pages or children:
            read.append(sm_url)
        found.update(u for u in pages if is_internal(u))
        queue.extend(c for c in children if c not in seen)
    return found, read
