"""Confronto tra due scansioni (A = precedente, B = più recente)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Crawl, Page
from .excel import write_table_workbook

P = Page.__table__.c

FIELDS: list[tuple[str, str]] = [
    ("status_code", "Status code"),
    ("indexable", "Indicizzabilità"),
    ("indexability_reason", "Motivo non indicizzabile"),
    ("title", "Title"),
    ("meta_description", "Meta description"),
    ("h1", "H1"),
    ("canonical", "Canonical"),
    ("meta_robots", "Meta robots"),
    ("redirect_url", "Redirect verso"),
    ("in_sitemap", "In sitemap"),
]
NUMERIC_FIELDS: list[tuple[str, str, float]] = [
    # (campo, etichetta, variazione relativa minima da segnalare)
    ("word_count", "Numero parole", 0.2),
    ("inlinks", "Inlink ricevuti", 0.5),
    ("depth", "Profondità di click", 0.0),
]
LOADED = ["url"] + [f for f, _ in FIELDS] + [f for f, _, _ in NUMERIC_FIELDS]


def _load(db: Session, crawl_id: int) -> dict[str, dict[str, Any]]:
    cols = [P[c] for c in LOADED]
    out: dict[str, dict[str, Any]] = {}
    for row in db.execute(select(*cols).where(P.crawl_id == crawl_id).execution_options(yield_per=5000)):
        out[row[0]] = dict(zip(LOADED, row))
    return out


def _fmt(value: Any) -> Any:
    if isinstance(value, bool):
        return "Sì" if value else "No"
    return value


def compare_crawls(db: Session, a: Crawl, b: Crawl) -> dict[str, Any]:
    pa, pb = _load(db, a.id), _load(db, b.id)
    added = sorted(set(pb) - set(pa))
    removed = sorted(set(pa) - set(pb))
    changes: list[tuple[str, str, Any, Any]] = []
    counts: dict[str, int] = {label: 0 for _, label in FIELDS}
    counts.update({label: 0 for _, label, _ in NUMERIC_FIELDS})
    for url in sorted(set(pa) & set(pb)):
        ra, rb = pa[url], pb[url]
        for field, label in FIELDS:
            if (ra[field] or None) != (rb[field] or None):
                changes.append((url, label, _fmt(ra[field]), _fmt(rb[field])))
                counts[label] += 1
        for field, label, threshold in NUMERIC_FIELDS:
            va, vb = ra[field], rb[field]
            if va == vb:
                continue
            if va is None or vb is None:
                changed = True
            else:
                base = max(abs(va), 1)
                changed = abs(vb - va) / base > threshold
            if changed:
                changes.append((url, label, va, vb))
                counts[label] += 1

    def status_bucket(rows: dict[str, dict[str, Any]], lo: int, hi: int) -> int:
        return sum(1 for r in rows.values() if r["status_code"] is not None and lo <= r["status_code"] < hi)

    def metrics(rows: dict[str, dict[str, Any]]) -> dict[str, int]:
        return {
            "URL totali": len(rows),
            "Indicizzabili": sum(1 for r in rows.values() if r["indexable"]),
            "Non indicizzabili": sum(1 for r in rows.values() if r["indexable"] is False),
            "Redirect 3xx": status_bucket(rows, 300, 400),
            "Errori 4xx": status_bucket(rows, 400, 500),
            "Errori 5xx": status_bucket(rows, 500, 600),
        }

    ma, mb = metrics(pa), metrics(pb)
    return {
        "a": a,
        "b": b,
        "metrics": [(k, ma[k], mb[k], mb[k] - ma[k]) for k in ma],
        "added": [(u, pb[u]["status_code"], _fmt(pb[u]["indexable"]), pb[u]["title"]) for u in added],
        "removed": [(u, pa[u]["status_code"], _fmt(pa[u]["indexable"]), pa[u]["title"]) for u in removed],
        "changes": changes,
        "change_counts": {k: v for k, v in counts.items() if v},
    }


def export_comparison(result: dict[str, Any], path: Path) -> Path:
    a, b = result["a"], result["b"]
    intro: list[tuple[str, Any]] = [
        ("Confronto scansioni", None),
        ("Scansione A (precedente)", f"#{a.id} – {a.start_url} – {a.started_at:%d/%m/%Y %H:%M}" if a.started_at else f"#{a.id}"),
        ("Scansione B (recente)", f"#{b.id} – {b.start_url} – {b.started_at:%d/%m/%Y %H:%M}" if b.started_at else f"#{b.id}"),
        ("URL nuove", len(result["added"])),
        ("URL rimosse", len(result["removed"])),
    ]
    for label, count in result["change_counts"].items():
        intro.append((f"Modifiche: {label}", count))
    sheets = [
        ("Metriche", ["Metrica", "A", "B", "Differenza"], [30, 12, 12, 12], result["metrics"]),
        ("URL nuove", ["URL", "Status", "Indicizzabile", "Title"], [70, 10, 12, 50], result["added"]),
        ("URL rimosse", ["URL", "Status", "Indicizzabile", "Title"], [70, 10, 12, 50], result["removed"]),
        ("Modifiche", ["URL", "Campo", "Prima (A)", "Dopo (B)"], [70, 22, 50, 50], result["changes"]),
    ]
    return write_table_workbook(path, sheets, intro)
