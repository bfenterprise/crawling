"""Gestione delle scansioni in background: avvio, stop, avanzamento, salvataggio."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import bindparam, delete, insert, update

from .config import settings
from .crawler.engine import CrawlOptions, Crawler, CrawlProgress
from .db import PAGE_COLUMNS, Crawl, Page, SessionLocal, engine, utcnow
from .excel import export_crawl
from .reports import compute_summary

log = logging.getLogger(__name__)

BOOL_DEFAULTS = {"in_sitemap", "is_orphan", "blocked_by_robots", "rendered_js", "redirect_loop"}
UPDATE_COLUMNS = [
    "inlinks", "inlink_sources", "depth", "in_sitemap", "is_orphan", "found_via",
    "redirect_final_url", "redirect_final_status", "redirect_hops", "redirect_loop",
]


def export_path(crawl_id: int) -> Path:
    return settings.exports_dir / f"crawl-{crawl_id}.xlsx"


class PageSink:
    """Accumula i record delle pagine e li scrive a blocchi nel database."""

    def __init__(self, crawl_id: int, batch_size: int = 250) -> None:
        self.crawl_id = crawl_id
        self.batch_size = batch_size
        self.buffer: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()

    async def add(self, rec: dict[str, Any]) -> None:
        row = {c: None for c in PAGE_COLUMNS}
        for c in BOOL_DEFAULTS:
            row[c] = False
        row.update({k: v for k, v in rec.items() if k in row})
        row["crawl_id"] = self.crawl_id
        row["crawled_at"] = utcnow()
        self.buffer.append(row)
        if len(self.buffer) >= self.batch_size:
            await self.flush()

    async def flush(self) -> None:
        async with self._lock:
            if not self.buffer:
                return
            batch, self.buffer = self.buffer, []
            await asyncio.to_thread(_insert_pages, batch)


def _insert_pages(rows: list[dict[str, Any]]) -> None:
    with engine.begin() as conn:
        conn.execute(insert(Page.__table__), rows)


def _apply_updates(crawl_id: int, updates: list[dict[str, Any]]) -> None:
    t = Page.__table__
    stmt = (
        update(t)
        .where(t.c.crawl_id == bindparam("_crawl_id"), t.c.url == bindparam("_url"))
        .values({c: bindparam(c) for c in UPDATE_COLUMNS})
    )
    with engine.begin() as conn:
        for i in range(0, len(updates), 2000):
            chunk = [
                {"_crawl_id": crawl_id, "_url": u["url"], **{c: u.get(c) for c in UPDATE_COLUMNS}}
                for u in updates[i : i + 2000]
            ]
            conn.execute(stmt, chunk)


@dataclass
class Job:
    crawl_id: int
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    progress: CrawlProgress = field(default_factory=CrawlProgress)
    task: asyncio.Task | None = None


class CrawlManager:
    def __init__(self) -> None:
        self.jobs: dict[int, Job] = {}
        self._sem: asyncio.Semaphore | None = None

    @property
    def sem(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(max(1, settings.max_concurrent_crawls))
        return self._sem

    def recover_interrupted(self) -> None:
        """All'avvio del server: le scansioni rimaste 'in corso' vengono marcate come interrotte."""
        with SessionLocal() as db:
            for crawl in db.query(Crawl).filter(Crawl.status.in_(["queued", "running", "stopping"])):
                crawl.status = "interrupted"
                crawl.finished_at = utcnow()
                crawl.error = "Il server è stato riavviato durante la scansione."
            db.commit()

    def start(self, crawl_id: int) -> Job:
        job = Job(crawl_id)
        self.jobs[crawl_id] = job
        job.task = asyncio.create_task(self._run(job))
        return job

    def stop(self, crawl_id: int) -> bool:
        job = self.jobs.get(crawl_id)
        if not job:
            return False
        job.stop_event.set()
        job.progress.phase = "Arresto in corso…"
        with SessionLocal() as db:
            crawl = db.get(Crawl, crawl_id)
            if crawl and crawl.status in ("queued", "running"):
                crawl.status = "stopping"
                db.commit()
        return True

    def progress(self, crawl_id: int) -> dict[str, Any] | None:
        job = self.jobs.get(crawl_id)
        return job.progress.as_dict() if job else None

    async def _set(self, crawl_id: int, **fields: Any) -> None:
        def _do() -> None:
            with SessionLocal() as db:
                crawl = db.get(Crawl, crawl_id)
                for k, v in fields.items():
                    setattr(crawl, k, v)
                db.commit()

        await asyncio.to_thread(_do)

    async def _run(self, job: Job) -> None:
        crawl_id = job.crawl_id
        try:
            async with self.sem:
                if job.stop_event.is_set():
                    await self._set(crawl_id, status="stopped", finished_at=utcnow())
                    return
                with SessionLocal() as db:
                    crawl = db.get(Crawl, crawl_id)
                    options = CrawlOptions.from_dict(crawl.options)
                await self._set(crawl_id, status="running", started_at=utcnow())
                sink = PageSink(crawl_id)
                crawler = Crawler(options, sink.add, job.stop_event, job.progress)
                try:
                    result = await crawler.run()
                finally:
                    await sink.flush()
                job.progress.phase = "Analisi dei collegamenti"
                await asyncio.to_thread(_apply_updates, crawl_id, result.pop("updates"))
                job.progress.phase = "Calcolo riepilogo"
                summary = await asyncio.to_thread(_summary, crawl_id)
                summary["crawl"] = result
                final_status = "stopped" if job.stop_event.is_set() else "completed"
                await self._set(
                    crawl_id,
                    summary_json=json.dumps(summary),
                    pages_crawled=job.progress.crawled,
                )
                job.progress.phase = "Creazione file Excel"
                await asyncio.to_thread(build_export, crawl_id)
                await self._set(crawl_id, status=final_status, finished_at=utcnow())
                job.progress.phase = "Completata" if final_status == "completed" else "Fermata"
        except asyncio.CancelledError:
            await self._set(crawl_id, status="interrupted", finished_at=utcnow())
            raise
        except Exception as exc:
            log.exception("Scansione %s fallita", crawl_id)
            job.progress.phase = "Errore"
            job.progress.message = str(exc)
            await self._set(
                crawl_id, status="failed", error=str(exc)[:2000], finished_at=utcnow(),
                pages_crawled=job.progress.crawled,
            )
        finally:
            job.progress.finished = time.monotonic()

    async def shutdown(self) -> None:
        for job in self.jobs.values():
            job.stop_event.set()
            if job.task and not job.task.done():
                job.task.cancel()
        pending = [j.task for j in self.jobs.values() if j.task and not j.task.done()]
        await asyncio.gather(*pending, return_exceptions=True)
        self.jobs.clear()
        self._sem = None


def _summary(crawl_id: int) -> dict[str, Any]:
    with SessionLocal() as db:
        return compute_summary(db, crawl_id)


def build_export(crawl_id: int) -> Path:
    with SessionLocal() as db:
        crawl = db.get(Crawl, crawl_id)
        return export_crawl(db, crawl, export_path(crawl_id))


def delete_crawl_data(crawl_id: int) -> None:
    with engine.begin() as conn:
        conn.execute(delete(Page.__table__).where(Page.__table__.c.crawl_id == crawl_id))
        conn.execute(delete(Crawl.__table__).where(Crawl.__table__.c.id == crawl_id))
    export_path(crawl_id).unlink(missing_ok=True)


manager = CrawlManager()
