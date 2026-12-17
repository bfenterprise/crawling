"""Rendering JavaScript con Playwright (Chromium headless)."""
from __future__ import annotations

import asyncio
import logging
import sys

from ..config import settings

log = logging.getLogger(__name__)

_BLOCKED_RESOURCES = {"image", "media", "font"}


class JsRenderer:
    def __init__(self, user_agent: str, max_pages: int = 4, timeout_ms: int = 30000) -> None:
        self.user_agent = user_agent
        self.timeout_ms = timeout_ms
        self._sem = asyncio.Semaphore(max(1, max_pages))
        self._pw = None
        self._browser = None
        self._context = None

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        base = {"headless": True, "args": ["--no-sandbox", "--disable-dev-shm-usage"]}
        attempts: list[dict] = []
        if settings.chromium_executable:
            attempts.append({"executable_path": settings.chromium_executable})
        if settings.browser_channel:
            attempts.append({"channel": settings.browser_channel})
        attempts.append({})  # Chromium installato con "playwright install"
        if sys.platform == "win32":
            attempts += [{"channel": "msedge"}, {"channel": "chrome"}]
        errors = []
        for extra in attempts:
            try:
                self._browser = await self._pw.chromium.launch(**base, **extra)
                break
            except Exception as exc:  # proviamo il browser successivo
                errors.append(f"{extra or 'chromium'}: {str(exc).splitlines()[0]}")
        if self._browser is None:
            await self._pw.stop()
            raise RuntimeError(
                "Nessun browser disponibile per il rendering JS. Installa Microsoft Edge o Google Chrome. "
                + " | ".join(errors)
            )
        self._context = await self._browser.new_context(user_agent=self.user_agent, java_script_enabled=True)

        async def _route(route):
            if route.request.resource_type in _BLOCKED_RESOURCES:
                await route.abort()
            else:
                await route.continue_()

        await self._context.route("**/*", _route)

    async def render(self, url: str) -> str:
        async with self._sem:
            page = await self._context.new_page()
            try:
                await page.goto(url, wait_until="load", timeout=self.timeout_ms)
                try:
                    await page.wait_for_load_state("networkidle", timeout=5000)
                except Exception:  # la pagina continua a fare richieste: usiamo lo stato attuale
                    pass
                return await page.content()
            finally:
                await page.close()

    async def close(self) -> None:
        for obj, method in ((self._context, "close"), (self._browser, "close"), (self._pw, "stop")):
            if obj is not None:
                try:
                    await getattr(obj, method)()
                except Exception:  # pragma: no cover
                    log.debug("Errore chiusura Playwright", exc_info=True)
