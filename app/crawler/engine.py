"""Motore di crawling asincrono."""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from array import array
from collections import deque
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import httpx

from ..config import settings as app_settings
from .discovery import RobotsInfo, collect_sitemap_urls, fetch_robots
from .parser import decode_html, parse_html
from .urls import Scope, host_of, normalize_url

log = logging.getLogger(__name__)

MAX_HTML_BYTES = 15 * 1024 * 1024
MAX_REDIRECT_HOPS = 20
MAX_TEXT = 2000


@dataclass
class CrawlOptions:
    start_url: str
    max_pages: int = 10000
    max_depth: int = 20
    concurrency: int = 5
    rate_limit: float = 0.0  # richieste al secondo, 0 = nessun limite
    respect_robots: bool = True
    user_agent: str = ""
    render_js: bool = False
    include_subdomains: bool = False
    use_sitemaps: bool = True
    timeout: float = 20.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CrawlOptions":
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        opts = cls(**known)
        if not opts.user_agent:
            opts.user_agent = app_settings.default_user_agent
        return opts


@dataclass
class CrawlProgress:
    phase: str = "In coda"
    crawled: int = 0
    queued: int = 0
    discovered: int = 0
    errors: int = 0
    sitemap_urls: int = 0
    started: float | None = None
    finished: float | None = None
    message: str | None = None
    recent: deque = field(default_factory=lambda: deque(maxlen=15))

    def as_dict(self) -> dict[str, Any]:
        elapsed = 0.0
        if self.started:
            elapsed = (self.finished or time.monotonic()) - self.started
        return {
            "phase": self.phase,
            "crawled": self.crawled,
            "queued": self.queued,
            "discovered": self.discovered,
            "errors": self.errors,
            "sitemap_urls": self.sitemap_urls,
            "elapsed": round(elapsed, 1),
            "rate": round(self.crawled / elapsed, 2) if elapsed > 0 else 0,
            "message": self.message,
            "recent": list(self.recent),
        }


class BlockedHostError(Exception):
    pass


class HostGuard:
    """Impedisce richieste verso IP privati/locali (SSRF), salvo configurazione."""

    def __init__(self, allow_private: bool) -> None:
        self.allow_private = allow_private
        self._cache: dict[str, bool] = {}

    async def check(self, host: str) -> None:
        if self.allow_private or not host:
            return
        if host not in self._cache:
            self._cache[host] = await self._is_public(host)
        if not self._cache[host]:
            raise BlockedHostError(f"Host non consentito (rete privata): {host}")

    @staticmethod
    async def _is_public(host: str) -> bool:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except socket.gaierror:
            return True  # lasciamo che sia httpx a segnalare l'errore DNS
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if not ip.is_global:
                return False
        return True


def compute_indexability(rec: dict[str, Any]) -> tuple[bool, str | None]:
    if rec.get("blocked_by_robots"):
        return False, "Bloccata da robots.txt"
    status = rec.get("status_code")
    if status is None:
        return False, "Nessuna risposta"
    if 300 <= status < 400:
        return False, "Redirect"
    if 400 <= status < 500:
        return False, f"Errore client {status}"
    if status >= 500:
        return False, f"Errore server {status}"
    if status != 200:
        return False, f"Status {status}"
    directives = " ".join(filter(None, [rec.get("meta_robots"), rec.get("x_robots_tag")])).lower()
    if "noindex" in directives or "none" in [d.strip() for d in directives.replace(";", ",").split(",")]:
        return False, "Noindex"
    canonical = rec.get("canonical")
    if canonical and canonical != rec["url"]:
        return False, "Canonicalizzata verso altra URL"
    return True, None


def _short(text: str | None, limit: int = MAX_TEXT) -> str | None:
    if text is None:
        return None
    return text if len(text) <= limit else text[: limit - 1] + "…"


SinkFn = Callable[[dict[str, Any]], Awaitable[None]]


class Crawler:
    def __init__(
        self,
        options: CrawlOptions,
        sink: SinkFn,
        stop_event: asyncio.Event | None = None,
        progress: CrawlProgress | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_private: bool | None = None,
    ) -> None:
        self.o = options
        self.sink = sink
        self.stop_event = stop_event or asyncio.Event()
        self.progress = progress or CrawlProgress()
        self._transport = transport
        self.guard = HostGuard(app_settings.allow_private_networks if allow_private is None else allow_private)

        start = normalize_url(options.start_url)
        if not start:
            raise ValueError("URL di partenza non valido")
        self.start_url = start
        self.scope = Scope(start, options.include_subdomains)

        self.urls: list[str] = []
        self.uids: dict[str, int] = {}
        self.phase_of: array = array("b")
        self.edges: dict[int, array] = {}
        self.redirects: dict[int, int] = {}
        self.redirect_raw: dict[int, str] = {}
        self.resolved_start_url: str | None = None
        self.status: dict[int, int | None] = {}
        self.sitemap_urls: set[str] = set()
        self.sitemaps_read: list[str] = []
        self.robots: dict[str, RobotsInfo] = {}
        self._robots_locks: dict[str, asyncio.Lock] = {}
        self.queue: asyncio.PriorityQueue = asyncio.PriorityQueue()
        self.fetched = 0
        self._rate_lock = asyncio.Lock()
        self._next_slot = 0.0
        self.renderer = None
        self.client: httpx.AsyncClient | None = None

    # ------------------------------------------------------------------ setup
    def _make_client(self) -> httpx.AsyncClient:
        limits = httpx.Limits(max_connections=self.o.concurrency * 2, max_keepalive_connections=self.o.concurrency)

        async def _guard_hook(request: httpx.Request) -> None:
            await self.guard.check(request.url.host)

        return httpx.AsyncClient(
            headers={
                "User-Agent": self.o.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
            },
            timeout=httpx.Timeout(self.o.timeout, connect=min(self.o.timeout, 15.0)),
            follow_redirects=False,
            limits=limits,
            transport=self._transport,
            event_hooks={"request": [_guard_hook]},
            max_redirects=10,
        )

    async def _resolve_start(self) -> None:
        """Segue i redirect della URL di partenza per includere gli host di destinazione."""
        try:
            resp = await self.client.get(self.start_url, follow_redirects=True)
        except BlockedHostError:
            raise
        except httpx.HTTPError as exc:
            self.progress.message = f"Attenzione: la URL di partenza non risponde ({exc.__class__.__name__})"
            return
        for r in [*resp.history, resp]:
            self.scope.add_host(r.url.host)
        self.resolved_start_url = normalize_url(str(resp.url))

    async def _robots_for(self, url: str) -> RobotsInfo:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self.robots:
            return self.robots[origin]
        lock = self._robots_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin not in self.robots:
                self.robots[origin] = await fetch_robots(self.client, origin)
        return self.robots[origin]

    async def _load_sitemaps(self) -> None:
        self.progress.phase = "Lettura sitemap"
        candidates: list[str] = []
        origins: list[str] = []
        for u in (self.start_url, self.resolved_start_url):
            if u:
                parts = urlsplit(u)
                origin = f"{parts.scheme}://{parts.netloc}"
                if origin not in origins:
                    origins.append(origin)
        for origin in origins:
            info = await self._robots_for(origin + "/")
            candidates.extend(info.sitemaps)
        if not candidates:
            base = origins[-1]
            candidates = [base + "/sitemap.xml", base + "/sitemap_index.xml"]
        found, read = await collect_sitemap_urls(self.client, candidates, self.scope.is_internal, self.stop_event)
        self.sitemap_urls = found
        self.sitemaps_read = read
        self.progress.sitemap_urls = len(found)

    # ---------------------------------------------------------------- queue
    def _enqueue(self, url: str, depth: int, phase: int) -> int | None:
        uid = self.uids.get(url)
        if uid is not None:
            return uid
        if len(self.urls) >= self.o.max_pages:
            return None
        uid = len(self.urls)
        self.urls.append(url)
        self.uids[url] = uid
        self.phase_of.append(phase)
        self.queue.put_nowait((phase, depth, uid))
        self.progress.discovered = len(self.urls)
        self.progress.queued = self.queue.qsize()
        return uid

    def _add_edge(self, src: int, dst: int) -> None:
        if src == dst:
            return
        arr = self.edges.get(src)
        if arr is None:
            arr = self.edges[src] = array("I")
        arr.append(dst)

    async def _throttle(self) -> None:
        if self.o.rate_limit <= 0:
            return
        async with self._rate_lock:
            now = time.monotonic()
            wait = self._next_slot - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._next_slot = max(now, self._next_slot) + 1.0 / self.o.rate_limit

    async def _worker(self) -> None:
        while True:
            phase, depth, uid = await self.queue.get()
            try:
                if not self.stop_event.is_set():
                    await self._process(uid, depth, phase)
            except Exception as exc:  # non deve mai fermare la scansione
                log.exception("Errore inatteso su %s", self.urls[uid])
                await self._emit(
                    {"url": self.urls[uid], "status_text": "Errore interno", "fetch_error": _short(str(exc), 500)},
                    uid,
                )
            finally:
                self.progress.queued = self.queue.qsize()
                self.queue.task_done()

    # -------------------------------------------------------------- process
    async def _emit(self, rec: dict[str, Any], uid: int) -> None:
        rec.setdefault("blocked_by_robots", False)
        rec["indexable"], rec["indexability_reason"] = compute_indexability(rec)
        self.status[uid] = rec.get("status_code")
        self.fetched += 1
        self.progress.crawled = self.fetched
        if rec.get("status_code") is None or rec["status_code"] >= 400:
            self.progress.errors += 1
        self.progress.recent.appendleft(
            {
                "url": rec["url"],
                "status": rec.get("status_code"),
                "status_text": rec.get("status_text"),
                "ms": rec.get("response_time_ms"),
            }
        )
        await self.sink(rec)

    async def _process(self, uid: int, depth: int, phase: int) -> None:
        url = self.urls[uid]
        rec: dict[str, Any] = {"url": url}

        robots = await self._robots_for(url)
        if not robots.allowed(url, self.o.user_agent):
            rec["blocked_by_robots"] = True
            if self.o.respect_robots:
                rec["status_text"] = "Bloccata da robots.txt"
                await self._emit(rec, uid)
                return

        await self._throttle()
        if self.stop_event.is_set():
            return
        t0 = time.perf_counter()
        body = b""
        try:
            async with self.client.stream("GET", url) as resp:
                ctype = resp.headers.get("content-type", "")
                is_html = "html" in ctype.lower()
                if is_html:
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes():
                        chunks.append(chunk)
                        total += len(chunk)
                        if total > MAX_HTML_BYTES:
                            break
                    body = b"".join(chunks)
                    size = len(body)
                else:
                    cl = resp.headers.get("content-length")
                    size = int(cl) if cl and cl.isdigit() else None
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                status = resp.status_code
                headers = resp.headers
        except BlockedHostError as exc:
            rec.update(status_text="Host bloccato", fetch_error=str(exc))
            await self._emit(rec, uid)
            return
        except httpx.TimeoutException:
            rec.update(status_text="Timeout", response_time_ms=int((time.perf_counter() - t0) * 1000))
            await self._emit(rec, uid)
            return
        except httpx.HTTPError as exc:
            rec.update(status_text="Errore di connessione", fetch_error=_short(f"{exc.__class__.__name__}: {exc}", 500))
            await self._emit(rec, uid)
            return

        try:
            reason = HTTPStatus(status).phrase
        except ValueError:
            reason = ""
        rec.update(
            status_code=status,
            status_text=reason,
            content_type=_short(ctype, 200) or None,
            response_time_ms=elapsed_ms,
            size_bytes=size,
            x_robots_tag=_short(", ".join(headers.get_list("x-robots-tag"))) or None,
        )

        if 300 <= status < 400:
            target = normalize_url(headers.get("location"), url)
            rec["redirect_url"] = target
            if target:
                self.redirect_raw[uid] = target
            if target and self.scope.is_internal(target):
                tuid = self._enqueue(target, depth, phase)
                if tuid is not None:
                    self.redirects[uid] = tuid
                    self._add_edge(uid, tuid)

        if is_html and 200 <= status < 300:
            html = decode_html(body, ctype)
            if self.renderer is not None and status == 200:
                try:
                    html = await self.renderer.render(url)
                    rec["rendered_js"] = True
                except Exception as exc:
                    rec["fetch_error"] = _short(f"Rendering JS fallito: {exc}", 500)
            self._apply_parsed(rec, uid, html, url, depth, phase, headers)

        await self._emit(rec, uid)

    def _apply_parsed(self, rec, uid, html, url, depth, phase, headers) -> None:
        p = parse_html(html, url)
        canonical = p.canonical
        if not canonical:
            # canonical via header HTTP Link: <...>; rel="canonical"
            for part in headers.get_list("link"):
                for item in part.split(","):
                    if 'rel="canonical"' in item.lower() or "rel=canonical" in item.lower():
                        href = item.split(";")[0].strip().strip("<>")
                        canonical = normalize_url(href, url)
        rec.update(
            title=_short(p.title),
            title_length=len(p.title) if p.title is not None else 0,
            title_count=p.title_count,
            meta_description=_short(p.meta_description),
            meta_description_length=len(p.meta_description) if p.meta_description is not None else 0,
            meta_robots=_short(p.meta_robots),
            canonical=canonical,
            hreflang=_short(" | ".join(p.hreflang), 5000) or None,
            hreflang_count=len(p.hreflang),
            html_lang=_short(p.html_lang, 50),
            h1=_short(p.h1[0]) if p.h1 else None,
            h1_2=_short(p.h1[1]) if len(p.h1) > 1 else None,
            h1_count=len(p.h1),
            h2=_short(p.h2[0]) if p.h2 else None,
            h2_count=len(p.h2),
            word_count=p.word_count,
            images_count=p.images_count,
            images_missing_alt=p.images_missing_alt,
            images_empty_alt=p.images_empty_alt,
            og_title=_short(p.og.get("og:title")),
            og_description=_short(p.og.get("og:description")),
            og_image=_short(p.og.get("og:image")),
            og_type=_short(p.og.get("og:type"), 100),
            structured_data_types=_short(", ".join(p.structured_types)) or None,
            structured_data_formats=", ".join(p.structured_formats) or None,
        )
        internal: set[str] = set()
        external: set[str] = set()
        for link, _nofollow in p.links:
            (internal if self.scope.is_internal(link) else external).add(link)
        rec["internal_outlinks"] = len(internal)
        rec["external_outlinks"] = len(external)
        next_depth = depth + 1
        for link in internal:
            if next_depth > self.o.max_depth and link not in self.uids:
                continue
            tuid = self._enqueue(link, next_depth, phase)
            if tuid is not None:
                self._add_edge(uid, tuid)

    # ------------------------------------------------------------------ run
    async def run(self) -> dict[str, Any]:
        self.progress.started = time.monotonic()
        self.progress.phase = "Avvio"
        self.client = self._make_client()
        try:
            await self.guard.check(host_of(self.start_url))
            await self._resolve_start()
            self.progress.phase = "Lettura robots.txt"
            await self._robots_for(self.start_url)
            if self.o.use_sitemaps:
                await self._load_sitemaps()
            if self.o.render_js:
                self.progress.phase = "Avvio browser headless"
                from .renderer import JsRenderer

                self.renderer = JsRenderer(self.o.user_agent, max_pages=min(self.o.concurrency, 6))
                await self.renderer.start()

            self.progress.phase = "Scansione"
            workers = [asyncio.create_task(self._worker()) for _ in range(self.o.concurrency)]
            try:
                self._enqueue(self.start_url, 0, 0)
                await self.queue.join()
                if self.sitemap_urls and not self.stop_event.is_set():
                    self.progress.phase = "Scansione URL solo in sitemap"
                    for url in sorted(self.sitemap_urls):
                        if url not in self.uids:
                            self._enqueue(url, 0, 1)
                    await self.queue.join()
            finally:
                for w in workers:
                    w.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
        finally:
            if self.renderer is not None:
                await self.renderer.close()
            await self.client.aclose()
        self.progress.phase = "Analisi"
        return self.analyze()

    # -------------------------------------------------------------- analyze
    def analyze(self) -> dict[str, Any]:
        """Calcola inlink, profondità di click, orfane, catene di redirect."""
        n = len(self.urls)
        crawled = set(self.status.keys())
        inlinks = [0] * n
        # per le URL non "200" conserviamo alcuni esempi di pagine che le linkano
        not_ok = {uid for uid, st in self.status.items() if st != 200}
        sources: dict[int, list[str]] = {}
        for src, targets in self.edges.items():
            for dst in set(targets):
                inlinks[dst] += 1
                if dst in not_ok:
                    lst = sources.setdefault(dst, [])
                    if len(lst) < 5:
                        lst.append(self.urls[src])

        depth: list[int | None] = [None] * n
        start_uid = self.uids.get(self.start_url)
        if start_uid is not None:
            depth[start_uid] = 0
            frontier = deque([start_uid])
            while frontier:
                cur = frontier.popleft()
                for dst in self.edges.get(cur, ()):
                    if depth[dst] is None:
                        depth[dst] = depth[cur] + 1
                        frontier.append(dst)

        updates: list[dict[str, Any]] = []
        for uid in crawled:
            url = self.urls[uid]
            if uid == start_uid:
                via = "URL di partenza"
            elif depth[uid] is not None:
                via = "Link interni"
            else:
                via = "Solo sitemap" if url in self.sitemap_urls else "Link da pagine non collegate"
            upd: dict[str, Any] = {
                "url": url,
                "inlinks": inlinks[uid],
                "inlink_sources": " | ".join(sources.get(uid, [])) or None,
                "depth": depth[uid],
                "in_sitemap": url in self.sitemap_urls,
                "is_orphan": url in self.sitemap_urls and depth[uid] is None,
                "found_via": via,
                "redirect_final_url": None,
                "redirect_final_status": None,
                "redirect_hops": None,
                "redirect_loop": False,
            }
            if uid in self.redirects or (self.status.get(uid) or 0) // 100 == 3:
                hops = 0
                cur = uid
                seen = {uid}
                loop = False
                final_url = None
                while True:
                    nxt = self.redirects.get(cur)
                    if nxt is None:
                        break
                    hops += 1
                    if nxt in seen or hops > MAX_REDIRECT_HOPS:
                        loop = True
                        final_url = self.urls[nxt]
                        break
                    seen.add(nxt)
                    cur = nxt
                    final_url = self.urls[cur]
                    if (self.status.get(cur) or 0) // 100 != 3:
                        break
                if hops == 0:
                    # redirect verso URL esterna o non scansionata
                    hops = 1
                    final_url = self.redirect_raw.get(uid)
                elif not loop and cur in self.redirect_raw and cur not in self.redirects:
                    # l'ultima URL interna rimanda all'esterno
                    hops += 1
                    final_url = self.redirect_raw[cur]
                upd.update(
                    redirect_hops=hops,
                    redirect_loop=loop,
                    redirect_final_url=final_url,
                    redirect_final_status=(
                        None if loop or final_url is None else self.status.get(self.uids.get(final_url, -1))
                    ),
                )
            updates.append(upd)

        return {
            "updates": updates,
            "sitemap_url_count": len(self.sitemap_urls),
            "sitemaps_read": self.sitemaps_read,
            "sitemap_not_crawled": len([u for u in self.sitemap_urls if u not in self.uids]),
            "robots_txt": {o: r.status for o, r in self.robots.items()},
            "hosts": sorted(self.scope.hosts),
        }
