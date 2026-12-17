"""Database (SQLite in WAL di default) e modelli."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    create_engine,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from .config import settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Client(Base):
    __tablename__ = "clients"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    crawls: Mapped[list["Crawl"]] = relationship(back_populates="client", order_by="Crawl.id.desc()")


class Crawl(Base):
    __tablename__ = "crawls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    start_url: Mapped[str] = mapped_column(Text, nullable=False)
    # queued | running | stopping | completed | stopped | failed | interrupted
    status: Mapped[str] = mapped_column(String(20), default="queued")
    settings_json: Mapped[str] = mapped_column(Text, default="{}")
    summary_json: Mapped[str] = mapped_column(Text, default="{}")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    pages_crawled: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    client: Mapped[Client] = relationship(back_populates="crawls")

    @property
    def options(self) -> dict[str, Any]:
        return json.loads(self.settings_json or "{}")

    @property
    def summary(self) -> dict[str, Any]:
        return json.loads(self.summary_json or "{}")

    @property
    def is_active(self) -> bool:
        return self.status in {"queued", "running", "stopping"}


class Page(Base):
    __tablename__ = "pages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    crawl_id: Mapped[int] = mapped_column(ForeignKey("crawls.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(200))
    status_code: Mapped[int | None] = mapped_column(Integer)
    status_text: Mapped[str | None] = mapped_column(String(200))
    redirect_url: Mapped[str | None] = mapped_column(Text)
    redirect_final_url: Mapped[str | None] = mapped_column(Text)
    redirect_final_status: Mapped[int | None] = mapped_column(Integer)
    redirect_hops: Mapped[int | None] = mapped_column(Integer)
    redirect_loop: Mapped[bool] = mapped_column(Boolean, default=False)
    response_time_ms: Mapped[int | None] = mapped_column(Integer)
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(Text)
    title_length: Mapped[int | None] = mapped_column(Integer)
    title_count: Mapped[int | None] = mapped_column(Integer)
    meta_description: Mapped[str | None] = mapped_column(Text)
    meta_description_length: Mapped[int | None] = mapped_column(Integer)
    meta_robots: Mapped[str | None] = mapped_column(Text)
    x_robots_tag: Mapped[str | None] = mapped_column(Text)
    canonical: Mapped[str | None] = mapped_column(Text)
    hreflang: Mapped[str | None] = mapped_column(Text)
    hreflang_count: Mapped[int | None] = mapped_column(Integer)
    html_lang: Mapped[str | None] = mapped_column(String(50))
    h1: Mapped[str | None] = mapped_column(Text)
    h1_2: Mapped[str | None] = mapped_column(Text)
    h1_count: Mapped[int | None] = mapped_column(Integer)
    h2: Mapped[str | None] = mapped_column(Text)
    h2_count: Mapped[int | None] = mapped_column(Integer)
    word_count: Mapped[int | None] = mapped_column(Integer)
    internal_outlinks: Mapped[int | None] = mapped_column(Integer)
    external_outlinks: Mapped[int | None] = mapped_column(Integer)
    inlinks: Mapped[int | None] = mapped_column(Integer)
    inlink_sources: Mapped[str | None] = mapped_column(Text)
    depth: Mapped[int | None] = mapped_column(Integer)
    images_count: Mapped[int | None] = mapped_column(Integer)
    images_missing_alt: Mapped[int | None] = mapped_column(Integer)
    images_empty_alt: Mapped[int | None] = mapped_column(Integer)
    og_title: Mapped[str | None] = mapped_column(Text)
    og_description: Mapped[str | None] = mapped_column(Text)
    og_image: Mapped[str | None] = mapped_column(Text)
    og_type: Mapped[str | None] = mapped_column(String(100))
    structured_data_types: Mapped[str | None] = mapped_column(Text)
    structured_data_formats: Mapped[str | None] = mapped_column(String(100))
    indexable: Mapped[bool | None] = mapped_column(Boolean)
    indexability_reason: Mapped[str | None] = mapped_column(String(200))
    in_sitemap: Mapped[bool] = mapped_column(Boolean, default=False)
    is_orphan: Mapped[bool] = mapped_column(Boolean, default=False)
    blocked_by_robots: Mapped[bool] = mapped_column(Boolean, default=False)
    rendered_js: Mapped[bool] = mapped_column(Boolean, default=False)
    found_via: Mapped[str | None] = mapped_column(String(30))
    crawled_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    fetch_error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_pages_crawl_url", "crawl_id", "url"),)


connect_args: dict[str, Any] = {}
if settings.database_url.startswith("sqlite"):
    connect_args = {"check_same_thread": False, "timeout": 60}

engine = create_engine(settings.database_url, connect_args=connect_args, pool_pre_ping=True)

if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - trivial
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=60000")
        cur.close()


SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

PAGE_COLUMNS = [c.name for c in Page.__table__.columns if c.name not in {"id"}]


def init_db() -> None:
    settings.ensure_dirs()
    Base.metadata.create_all(engine)
