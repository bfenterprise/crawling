"""Definizione dei problemi SEO e calcolo dei conteggi di riepilogo."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterator

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from .config import settings
from .db import Page

P = Page.__table__.c


def _html_ok():
    return and_(P.status_code == 200, P.content_type.ilike("%html%"))


def _dupe_counts(column, crawl_id: int):
    """Valori duplicati tra le pagine indicizzabili, con il numero di occorrenze."""
    return (
        select(column.label("value"), func.count().label("occ"))
        .where(P.crawl_id == crawl_id, _html_ok(), P.indexable.is_(True), column.is_not(None), column != "")
        .group_by(column)
        .having(func.count() > 1)
        .subquery()
    )


@dataclass
class Issue:
    key: str
    sheet: str
    label: str
    description: str
    columns: list[tuple[str, str]]  # (intestazione, colonna o espressione)
    where: Callable[[int], Any]
    order: list[Any]
    dupe_of: str | None = None  # colonna di cui cercare i duplicati

    def query(self, crawl_id: int):
        if self.dupe_of:
            dup = _dupe_counts(P[self.dupe_of], crawl_id)
            cols = [dup.c.occ if name == "occ" else P[name] for _, name in self.columns]
            return (
                select(*cols)
                .select_from(Page.__table__.join(dup, P[self.dupe_of] == dup.c.value))
                .where(P.crawl_id == crawl_id, _html_ok(), P.indexable.is_(True))
                .order_by(*self.order)
            )
        cols = [P[name] for _, name in self.columns]
        return select(*cols).where(P.crawl_id == crawl_id, self.where(crawl_id)).order_by(*self.order)

    def count(self, db: Session, crawl_id: int) -> int:
        return db.execute(select(func.count()).select_from(self.query(crawl_id).order_by(None).subquery())).scalar_one()

    def rows(self, db: Session, crawl_id: int) -> Iterator[tuple]:
        result = db.execute(self.query(crawl_id).execution_options(yield_per=2000))
        for row in result:
            yield tuple(row)


def build_issues() -> list[Issue]:
    tmax = settings.title_max_length
    dmax = settings.description_max_length
    return [
        Issue(
            "title_missing", "Title mancanti", "Title mancante",
            "Pagine HTML con status 200 senza tag title o con title vuoto.",
            [("URL", "url"), ("Indicizzabile", "indexable"), ("H1", "h1")],
            lambda cid: and_(_html_ok(), or_(P.title.is_(None), P.title == "")),
            [P.url],
        ),
        Issue(
            "title_duplicate", "Title duplicati", "Title duplicato",
            "Pagine indicizzabili che condividono lo stesso title.",
            [("URL", "url"), ("Title", "title"), ("Occorrenze", "occ")],
            lambda cid: None,
            [P.title, P.url],
            dupe_of="title",
        ),
        Issue(
            "title_too_long", "Title troppo lunghi", f"Title oltre {tmax} caratteri",
            f"Title più lunghi di {tmax} caratteri: rischiano di essere troncati in SERP.",
            [("URL", "url"), ("Title", "title"), ("Lunghezza", "title_length")],
            lambda cid: and_(_html_ok(), P.title_length > tmax),
            [P.title_length.desc(), P.url],
        ),
        Issue(
            "desc_missing", "Description mancanti", "Meta description mancante",
            "Pagine HTML con status 200 senza meta description o con description vuota.",
            [("URL", "url"), ("Indicizzabile", "indexable"), ("Title", "title")],
            lambda cid: and_(_html_ok(), or_(P.meta_description.is_(None), P.meta_description == "")),
            [P.url],
        ),
        Issue(
            "desc_duplicate", "Description duplicate", "Meta description duplicata",
            "Pagine indicizzabili che condividono la stessa meta description.",
            [("URL", "url"), ("Meta description", "meta_description"), ("Occorrenze", "occ")],
            lambda cid: None,
            [P.meta_description, P.url],
            dupe_of="meta_description",
        ),
        Issue(
            "desc_too_long", "Description troppo lunghe", f"Description oltre {dmax} caratteri",
            f"Meta description più lunghe di {dmax} caratteri.",
            [("URL", "url"), ("Meta description", "meta_description"), ("Lunghezza", "meta_description_length")],
            lambda cid: and_(_html_ok(), P.meta_description_length > dmax),
            [P.meta_description_length.desc(), P.url],
        ),
        Issue(
            "h1_missing", "H1 mancanti", "H1 mancante",
            "Pagine HTML con status 200 senza alcun H1.",
            [("URL", "url"), ("Indicizzabile", "indexable"), ("Title", "title")],
            lambda cid: and_(_html_ok(), P.h1_count == 0),
            [P.url],
        ),
        Issue(
            "h1_multiple", "H1 multipli", "Più di un H1",
            "Pagine con due o più H1.",
            [("URL", "url"), ("Numero H1", "h1_count"), ("H1", "h1"), ("H1 (2°)", "h1_2")],
            lambda cid: and_(_html_ok(), P.h1_count > 1),
            [P.h1_count.desc(), P.url],
        ),
        Issue(
            "client_errors", "Errori 4xx", "Errori client (4xx)",
            "URL interne che rispondono con un errore 4xx.",
            [("URL", "url"), ("Status", "status_code"), ("Inlink", "inlinks"), ("Linkata da (esempi)", "inlink_sources")],
            lambda cid: and_(P.status_code >= 400, P.status_code < 500),
            [P.inlinks.desc(), P.url],
        ),
        Issue(
            "server_errors", "Errori 5xx", "Errori server (5xx) o senza risposta",
            "URL che rispondono 5xx, vanno in timeout o non rispondono.",
            [("URL", "url"), ("Status", "status_code"), ("Stato", "status_text"), ("Inlink", "inlinks"),
             ("Linkata da (esempi)", "inlink_sources")],
            lambda cid: or_(P.status_code >= 500, and_(P.status_code.is_(None), P.blocked_by_robots.is_(False))),
            [P.inlinks.desc(), P.url],
        ),
        Issue(
            "redirect_chains", "Catene di redirect", "Catene o loop di redirect",
            "Redirect che passano per due o più salti prima della destinazione, oppure in loop.",
            [("URL", "url"), ("Status", "status_code"), ("Salti", "redirect_hops"),
             ("Destinazione finale", "redirect_final_url"), ("Status finale", "redirect_final_status"),
             ("Loop", "redirect_loop"), ("Inlink", "inlinks")],
            lambda cid: or_(P.redirect_hops >= 2, P.redirect_loop.is_(True)),
            [P.redirect_hops.desc(), P.url],
        ),
        Issue(
            "non_indexable", "Non indicizzabili", "Pagine non indicizzabili",
            "URL che non possono essere indicizzate, con il motivo.",
            [("URL", "url"), ("Status", "status_code"), ("Motivo", "indexability_reason"),
             ("Canonical", "canonical"), ("Meta robots", "meta_robots"), ("X-Robots-Tag", "x_robots_tag"),
             ("In sitemap", "in_sitemap")],
            lambda cid: P.indexable.is_(False),
            [P.indexability_reason, P.url],
        ),
        Issue(
            "orphans", "Pagine orfane", "Pagine orfane",
            "URL presenti in sitemap ma non raggiungibili seguendo i link interni dalla URL di partenza.",
            [("URL", "url"), ("Status", "status_code"), ("Indicizzabile", "indexable"), ("Title", "title")],
            lambda cid: P.is_orphan.is_(True),
            [P.url],
        ),
        Issue(
            "non_indexable_in_sitemap", "Non indicizz. in sitemap", "Non indicizzabili presenti in sitemap",
            "URL in sitemap che non sono indicizzabili (redirect, errori, noindex, canonical).",
            [("URL", "url"), ("Status", "status_code"), ("Motivo", "indexability_reason")],
            lambda cid: and_(P.in_sitemap.is_(True), P.indexable.is_(False)),
            [P.url],
        ),
        Issue(
            "images_missing_alt", "Immagini senza alt", "Pagine con immagini senza alt",
            "Pagine che contengono immagini prive dell'attributo alt.",
            [("URL", "url"), ("Immagini", "images_count"), ("Senza alt", "images_missing_alt")],
            lambda cid: P.images_missing_alt > 0,
            [P.images_missing_alt.desc(), P.url],
        ),
    ]


ISSUES = build_issues()


def compute_summary(db: Session, crawl_id: int) -> dict[str, Any]:
    base = select(func.count()).select_from(Page.__table__).where(P.crawl_id == crawl_id)

    def count(*conds) -> int:
        return db.execute(base.where(*conds)).scalar_one()

    avg_ms = db.execute(
        select(func.avg(P.response_time_ms)).where(P.crawl_id == crawl_id, P.response_time_ms.is_not(None))
    ).scalar()
    overview = {
        "total": count(),
        "html": count(P.content_type.ilike("%html%")),
        "indexable": count(P.indexable.is_(True)),
        "non_indexable": count(P.indexable.is_(False)),
        "status_2xx": count(P.status_code >= 200, P.status_code < 300),
        "status_3xx": count(P.status_code >= 300, P.status_code < 400),
        "status_4xx": count(P.status_code >= 400, P.status_code < 500),
        "status_5xx": count(P.status_code >= 500),
        "no_response": count(P.status_code.is_(None), P.blocked_by_robots.is_(False)),
        "blocked_robots": count(P.blocked_by_robots.is_(True)),
        "in_sitemap": count(P.in_sitemap.is_(True)),
        "avg_response_ms": int(avg_ms) if avg_ms is not None else None,
    }
    issues = {issue.key: issue.count(db, crawl_id) for issue in ISSUES}
    return {"overview": overview, "issues": issues}


OVERVIEW_LABELS = [
    ("total", "URL scansionate"),
    ("html", "Pagine HTML"),
    ("indexable", "Indicizzabili"),
    ("non_indexable", "Non indicizzabili"),
    ("status_2xx", "Status 2xx"),
    ("status_3xx", "Redirect 3xx"),
    ("status_4xx", "Errori 4xx"),
    ("status_5xx", "Errori 5xx"),
    ("no_response", "Senza risposta / timeout"),
    ("blocked_robots", "Bloccate da robots.txt"),
    ("in_sitemap", "URL presenti in sitemap"),
    ("avg_response_ms", "Tempo di risposta medio (ms)"),
]
