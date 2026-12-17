"""Export Excel in streaming (openpyxl write-only) per gestire decine di migliaia di righe."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Crawl, Page
from .reports import ISSUES, OVERVIEW_LABELS, compute_summary

P = Page.__table__.c
MAX_CELL = 32000

HEADER_FONT = Font(bold=True, color="FFFFFF")
HEADER_FILL = PatternFill("solid", fgColor="1F4E79")
TITLE_FONT = Font(bold=True, size=14)
BOLD = Font(bold=True)
LINK_FONT = Font(color="0563C1", underline="single")

# (intestazione, colonna, larghezza)
ALL_URL_COLUMNS: list[tuple[str, str, int]] = [
    ("URL", "url", 60),
    ("Status code", "status_code", 10),
    ("Stato", "status_text", 18),
    ("Tipo contenuto", "content_type", 22),
    ("Indicizzabile", "indexable", 12),
    ("Motivo non indicizzabile", "indexability_reason", 26),
    ("Redirect verso", "redirect_url", 45),
    ("Destinazione finale redirect", "redirect_final_url", 45),
    ("Status finale redirect", "redirect_final_status", 12),
    ("Salti redirect", "redirect_hops", 10),
    ("Tempo di risposta (ms)", "response_time_ms", 12),
    ("Peso pagina (byte)", "size_bytes", 12),
    ("Title", "title", 50),
    ("Lunghezza title", "title_length", 10),
    ("Numero title", "title_count", 10),
    ("Meta description", "meta_description", 60),
    ("Lunghezza description", "meta_description_length", 10),
    ("Meta robots", "meta_robots", 20),
    ("X-Robots-Tag", "x_robots_tag", 20),
    ("Canonical", "canonical", 45),
    ("Hreflang", "hreflang", 40),
    ("Numero hreflang", "hreflang_count", 10),
    ("Lingua (html lang)", "html_lang", 10),
    ("H1", "h1", 40),
    ("H1 (2°)", "h1_2", 30),
    ("Numero H1", "h1_count", 10),
    ("H2", "h2", 40),
    ("Numero H2", "h2_count", 10),
    ("Numero parole", "word_count", 10),
    ("Link interni in uscita", "internal_outlinks", 10),
    ("Link esterni in uscita", "external_outlinks", 10),
    ("Inlink ricevuti", "inlinks", 10),
    ("Profondità di click", "depth", 10),
    ("Immagini", "images_count", 10),
    ("Immagini senza alt", "images_missing_alt", 10),
    ("Immagini con alt vuoto", "images_empty_alt", 10),
    ("OG title", "og_title", 35),
    ("OG description", "og_description", 40),
    ("OG image", "og_image", 40),
    ("OG type", "og_type", 12),
    ("Dati strutturati (tipi)", "structured_data_types", 30),
    ("Dati strutturati (formati)", "structured_data_formats", 18),
    ("In sitemap", "in_sitemap", 10),
    ("Orfana", "is_orphan", 10),
    ("Bloccata da robots.txt", "blocked_by_robots", 10),
    ("Rendering JS", "rendered_js", 10),
    ("Scoperta tramite", "found_via", 18),
    ("Errore", "fetch_error", 30),
]


def _clean(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return "Sì" if value else "No"
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
        if len(value) > MAX_CELL:
            value = value[: MAX_CELL - 1] + "…"
    return value


class SheetWriter:
    def __init__(self, ws) -> None:
        self.ws = ws

    @classmethod
    def create(cls, wb: Workbook, title: str) -> "SheetWriter":
        return cls(wb.create_sheet(title=title[:31]))

    def _cell(self, value: Any, font: Font | None = None, fill: PatternFill | None = None) -> WriteOnlyCell:
        cell = WriteOnlyCell(self.ws, value=_clean(value))
        if isinstance(cell.value, str) and cell.value.startswith("="):
            cell.data_type = "s"  # evita che testo come "=..." diventi una formula
        if font:
            cell.font = font
        if fill:
            cell.fill = fill
        return cell

    def table(self, headers: list[str], widths: list[int], rows: Iterable[Iterable[Any]]) -> int:
        """Scrive una tabella con intestazioni bloccate e filtri. Restituisce il numero di righe."""
        for i, width in enumerate(widths, start=1):
            self.ws.column_dimensions[get_column_letter(i)].width = width
        self.ws.freeze_panes = "B2" if len(headers) > 1 else "A2"
        self.ws.append([self._cell(h, HEADER_FONT, HEADER_FILL) for h in headers])
        n = 0
        for row in rows:
            self.ws.append([self._cell(v) for v in row])
            n += 1
        last_col = get_column_letter(len(headers))
        self.ws.auto_filter.ref = f"A1:{last_col}{max(n + 1, 2)}"
        return n


def _hyperlink(sheet: str, text: str) -> str:
    return f'=HYPERLINK("#\'{sheet}\'!A1","{text.replace(chr(34), "")}")'


def export_crawl(db: Session, crawl: Crawl, path: Path) -> Path:
    summary = compute_summary(db, crawl.id)
    wb = Workbook(write_only=True)

    # --- Riepilogo (scritto per primo, così è il primo foglio)
    ws = wb.create_sheet("Riepilogo")
    ws.column_dimensions["A"].width = 42
    ws.column_dimensions["B"].width = 18
    ws.column_dimensions["C"].width = 90
    sw = SheetWriter(ws)
    opts = crawl.options
    ws.append([sw._cell("Report SEO crawl", TITLE_FONT)])
    ws.append([sw._cell("Cliente", BOLD), sw._cell(crawl.client.name if crawl.client else "")])
    ws.append([sw._cell("URL di partenza", BOLD), sw._cell(crawl.start_url)])
    ws.append([sw._cell("Data scansione", BOLD), sw._cell(
        crawl.started_at.strftime("%d/%m/%Y %H:%M") + " UTC" if crawl.started_at else "")])
    ws.append([sw._cell("Stato", BOLD), sw._cell(STATUS_LABELS.get(crawl.status, crawl.status))])
    ws.append([sw._cell("Impostazioni", BOLD), sw._cell(
        f"max {opts.get('max_pages')} pagine, profondità {opts.get('max_depth')}, "
        f"{opts.get('concurrency')} richieste parallele, "
        f"limite {opts.get('rate_limit') or 'nessuno'} req/s, "
        f"robots.txt {'rispettato' if opts.get('respect_robots', True) else 'ignorato'}, "
        f"JS {'sì' if opts.get('render_js') else 'no'}")])
    ws.append([sw._cell("User agent", BOLD), sw._cell(opts.get("user_agent"))])
    extra = crawl.summary.get("crawl", {})
    if extra.get("sitemaps_read") is not None:
        ws.append([sw._cell("Sitemap lette", BOLD), sw._cell(len(extra.get("sitemaps_read") or [])),
                   sw._cell(", ".join((extra.get("sitemaps_read") or [])[:10]))])
        ws.append([sw._cell("URL in sitemap non scansionate", BOLD),
                   sw._cell(extra.get("sitemap_not_crawled", 0)),
                   sw._cell("Esclusi dal limite di pagine o non raggiunti")])
    ws.append([])
    ws.append([sw._cell("Panoramica", HEADER_FONT, HEADER_FILL), sw._cell("Totale", HEADER_FONT, HEADER_FILL)])
    for key, label in OVERVIEW_LABELS:
        ws.append([sw._cell(label), sw._cell(summary["overview"].get(key))])
    ws.append([])
    ws.append([sw._cell("Problema", HEADER_FONT, HEADER_FILL), sw._cell("URL coinvolte", HEADER_FONT, HEADER_FILL),
               sw._cell("Descrizione", HEADER_FONT, HEADER_FILL)])
    for issue in ISSUES:
        link = WriteOnlyCell(ws, value=_hyperlink(issue.sheet[:31], issue.label))
        link.font = LINK_FONT
        ws.append([link, sw._cell(summary["issues"][issue.key]), sw._cell(issue.description)])
    ws.freeze_panes = "A2"

    # --- Tutte le URL
    all_sheet = SheetWriter.create(wb, "Tutte le URL")
    cols = [P[c] for _, c, _ in ALL_URL_COLUMNS]
    result = db.execute(select(*cols).where(P.crawl_id == crawl.id).order_by(P.id).execution_options(yield_per=2000))
    all_sheet.table([h for h, _, _ in ALL_URL_COLUMNS], [w for _, _, w in ALL_URL_COLUMNS], (tuple(r) for r in result))

    # --- Fogli dei problemi
    widths = {"url": 60, "title": 50, "meta_description": 60, "canonical": 45, "redirect_final_url": 50,
              "inlink_sources": 80, "h1": 40, "h1_2": 40, "indexability_reason": 28}
    for issue in ISSUES:
        sheet = SheetWriter.create(wb, issue.sheet)
        sheet.table(
            [h for h, _ in issue.columns],
            [widths.get(c, 14) for _, c in issue.columns],
            issue.rows(db, crawl.id),
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    wb.save(tmp)
    os.replace(tmp, path)
    return path


STATUS_LABELS = {
    "queued": "In coda",
    "running": "In corso",
    "stopping": "In arresto",
    "completed": "Completata",
    "stopped": "Fermata dall'utente",
    "failed": "Fallita",
    "interrupted": "Interrotta (riavvio del server)",
}


def export_filename(crawl: Crawl) -> str:
    from urllib.parse import urlsplit

    host = (urlsplit(crawl.start_url).hostname or "sito").replace(".", "-")
    date = (crawl.started_at or crawl.created_at or datetime.utcnow()).strftime("%Y%m%d-%H%M")
    return f"crawl-{crawl.id}-{host}-{date}.xlsx"


def write_table_workbook(path: Path, sheets: list[tuple[str, list[str], list[int], Iterable[Iterable[Any]]]],
                         intro: list[tuple[str, Any]] | None = None) -> Path:
    """Utility generica: un foglio di riepilogo opzionale e N tabelle."""
    wb = Workbook(write_only=True)
    if intro:
        ws = wb.create_sheet("Riepilogo")
        ws.column_dimensions["A"].width = 45
        ws.column_dimensions["B"].width = 60
        sw = SheetWriter(ws)
        for label, value in intro:
            ws.append([sw._cell(label, BOLD if value is not None else TITLE_FONT), sw._cell(value)])
    for title, headers, widths, rows in sheets:
        SheetWriter.create(wb, title).table(headers, widths, rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    wb.save(tmp)
    os.replace(tmp, path)
    return path
