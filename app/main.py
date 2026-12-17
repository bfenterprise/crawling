"""Applicazione FastAPI: interfaccia web e API."""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from .auth import (
    LoginRequired,
    admin_user,
    csrf_token,
    current_user,
    ensure_admin,
    get_db,
    hash_password,
    verify_csrf,
    verify_password,
)
from .compare import compare_crawls, export_comparison
from .config import settings
from .crawler.urls import normalize_url
from .db import Client, Crawl, User, init_db
from .excel import STATUS_LABELS, export_filename
from .manager import build_export, delete_crawl_data, export_path, manager
from .reports import ISSUES, OVERVIEW_LABELS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
BASE_DIR = Path(__file__).parent


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    ensure_admin()
    manager.recover_interrupted()
    yield
    await manager.shutdown()


app = FastAPI(title="SEO Crawler", lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="seocrawler_session",
    same_site="lax",
    https_only=settings.secure_cookies,
    max_age=60 * 60 * 24 * 14,
)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.globals.update(
    csrf_token=csrf_token,
    STATUS_LABELS=STATUS_LABELS,
    ISSUES=ISSUES,
    OVERVIEW_LABELS=OVERVIEW_LABELS,
    settings=settings,
)
templates.env.filters["dt"] = lambda d: d.strftime("%d/%m/%Y %H:%M") if d else "–"

CurrentUser = Annotated[User, Depends(current_user)]
DB = Annotated[Session, Depends(get_db)]
CSRF = [Depends(verify_csrf)]


@app.exception_handler(LoginRequired)
async def _login_required(request: Request, _exc: LoginRequired):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "Login richiesto"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


def render(request: Request, name: str, user: User | None = None, status_code: int = 200, **ctx):
    return templates.TemplateResponse(request, name, {"user": user, **ctx}, status_code=status_code)


# ---------------------------------------------------------------- login
@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: DB):
    if settings.desktop_mode:
        return RedirectResponse("/", status_code=303)
    no_users = db.execute(select(func.count()).select_from(User)).scalar_one() == 0
    return render(request, "login.html", no_users=no_users)


@app.post("/login", dependencies=CSRF)
def login(request: Request, db: DB, username: str = Form(...), password: str = Form(...)):
    user = db.query(User).filter(User.username == username.strip()).first()
    if not user or not verify_password(password, user.password_hash):
        return render(request, "login.html", error="Credenziali non valide", status_code=401, no_users=False)
    request.session.clear()
    request.session["uid"] = user.id
    return RedirectResponse("/", status_code=303)


@app.post("/logout", dependencies=CSRF)
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/healthz")
def healthz():
    return {"ok": True}


# ------------------------------------------------------------ dashboard
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, user: CurrentUser, db: DB):
    clients = db.query(Client).order_by(Client.name).all()
    crawls = db.query(Crawl).order_by(Crawl.id.desc()).limit(20).all()
    return render(request, "dashboard.html", user, clients=clients, crawls=crawls)


def _bool(value: str | None) -> bool:
    return value in ("on", "true", "1", "yes")


@app.post("/crawls", dependencies=CSRF)
async def create_crawl(
    request: Request,
    user: CurrentUser,
    db: DB,
    url: str = Form(...),
    client_id: str = Form(""),
    new_client: str = Form(""),
    max_pages: int = Form(10000),
    max_depth: int = Form(20),
    concurrency: int = Form(5),
    rate_limit: float = Form(0),
    user_agent: str = Form(""),
    respect_robots: str | None = Form(None),
    use_sitemaps: str | None = Form(None),
    render_js: str | None = Form(None),
    include_subdomains: str | None = Form(None),
):
    if "://" not in url.strip():
        url = "https://" + url.strip()
    start = normalize_url(url)
    errors = []
    if not start:
        errors.append("URL non valido.")
    client = None
    if new_client.strip():
        name = new_client.strip()[:200]
        client = db.query(Client).filter(Client.name == name).first() or Client(name=name)
        db.add(client)
    elif client_id.strip():
        client = db.get(Client, int(client_id))
    if client is None:
        errors.append("Seleziona un cliente o creane uno nuovo.")
    if errors:
        clients = db.query(Client).order_by(Client.name).all()
        crawls = db.query(Crawl).order_by(Crawl.id.desc()).limit(20).all()
        return render(request, "dashboard.html", user, clients=clients, crawls=crawls, errors=errors,
                      status_code=400)
    options = {
        "start_url": start,
        "max_pages": max(1, min(max_pages, settings.max_pages_limit)),
        "max_depth": max(0, min(max_depth, 1000)),
        "concurrency": max(1, min(concurrency, 50)),
        "rate_limit": max(0.0, min(rate_limit, 100.0)),
        "user_agent": user_agent.strip()[:500] or settings.default_user_agent,
        "respect_robots": _bool(respect_robots),
        "use_sitemaps": _bool(use_sitemaps),
        "render_js": _bool(render_js),
        "include_subdomains": _bool(include_subdomains),
    }
    crawl = Crawl(client=client, start_url=start, settings_json=json.dumps(options), created_by=user.username)
    db.add(crawl)
    db.commit()
    manager.start(crawl.id)
    return RedirectResponse(f"/crawls/{crawl.id}", status_code=303)


def _get_crawl(db: Session, crawl_id: int) -> Crawl:
    crawl = db.get(Crawl, crawl_id)
    if not crawl:
        raise HTTPException(404, "Scansione non trovata")
    return crawl


@app.get("/crawls/{crawl_id}", response_class=HTMLResponse)
def crawl_detail(request: Request, crawl_id: int, user: CurrentUser, db: DB):
    crawl = _get_crawl(db, crawl_id)
    return render(request, "crawl.html", user, crawl=crawl, progress=manager.progress(crawl_id))


@app.get("/api/crawls/{crawl_id}/status")
def crawl_status(crawl_id: int, user: CurrentUser, db: DB):
    crawl = _get_crawl(db, crawl_id)
    return {
        "id": crawl.id,
        "status": crawl.status,
        "status_label": STATUS_LABELS.get(crawl.status, crawl.status),
        "active": crawl.is_active,
        "pages_crawled": crawl.pages_crawled,
        "error": crawl.error,
        "progress": manager.progress(crawl_id),
        "summary": crawl.summary if not crawl.is_active else None,
        "export_ready": export_path(crawl_id).exists(),
    }


@app.post("/crawls/{crawl_id}/stop", dependencies=CSRF)
def stop_crawl(request: Request, crawl_id: int, user: CurrentUser, db: DB):
    _get_crawl(db, crawl_id)
    manager.stop(crawl_id)
    if request.headers.get("x-csrf-token"):
        return {"ok": True}
    return RedirectResponse(f"/crawls/{crawl_id}", status_code=303)


@app.post("/crawls/{crawl_id}/delete", dependencies=CSRF)
def delete_crawl(crawl_id: int, user: CurrentUser, db: DB):
    crawl = _get_crawl(db, crawl_id)
    if crawl.is_active:
        raise HTTPException(409, "Ferma la scansione prima di eliminarla")
    client_id = crawl.client_id
    db.close()
    delete_crawl_data(crawl_id)
    return RedirectResponse(f"/clients/{client_id}", status_code=303)


@app.get("/crawls/{crawl_id}/download")
def download_crawl(crawl_id: int, user: CurrentUser, db: DB):
    crawl = _get_crawl(db, crawl_id)
    if crawl.is_active:
        raise HTTPException(409, "La scansione è ancora in corso")
    path = export_path(crawl_id)
    if not path.exists():
        build_export(crawl_id)
    return FileResponse(
        path,
        filename=export_filename(crawl),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# --------------------------------------------------------------- clients
@app.get("/clients/{client_id}", response_class=HTMLResponse)
def client_detail(request: Request, client_id: int, user: CurrentUser, db: DB):
    client = db.get(Client, client_id)
    if not client:
        raise HTTPException(404, "Cliente non trovato")
    return render(request, "client.html", user, client=client, crawls=client.crawls)


@app.post("/clients", dependencies=CSRF)
def create_client(user: CurrentUser, db: DB, name: str = Form(...)):
    name = name.strip()[:200]
    if not name:
        raise HTTPException(400, "Nome obbligatorio")
    client = db.query(Client).filter(Client.name == name).first()
    if not client:
        client = Client(name=name)
        db.add(client)
        db.commit()
    return RedirectResponse(f"/clients/{client.id}", status_code=303)


# --------------------------------------------------------------- compare
def _compare_pair(db: Session, a: int, b: int) -> tuple[Crawl, Crawl]:
    ca, cb = _get_crawl(db, a), _get_crawl(db, b)
    if ca.is_active or cb.is_active:
        raise HTTPException(409, "Entrambe le scansioni devono essere terminate")
    if ca.id > cb.id:  # A è sempre la scansione più vecchia
        ca, cb = cb, ca
    return ca, cb


@app.get("/compare", response_class=HTMLResponse)
def compare_page(request: Request, a: int, b: int, user: CurrentUser, db: DB):
    ca, cb = _compare_pair(db, a, b)
    result = compare_crawls(db, ca, cb)
    return render(request, "compare.html", user, r=result, preview=300)


@app.get("/compare/download")
def compare_download(a: int, b: int, user: CurrentUser, db: DB):
    ca, cb = _compare_pair(db, a, b)
    result = compare_crawls(db, ca, cb)
    path = settings.exports_dir / f"compare-{ca.id}-{cb.id}.xlsx"
    export_comparison(result, path)
    return FileResponse(
        path,
        filename=f"confronto-{ca.id}-vs-{cb.id}.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# ----------------------------------------------------------------- users
@app.get("/users", response_class=HTMLResponse)
def users_page(request: Request, db: DB, user: User = Depends(admin_user)):
    return render(request, "users.html", user, users=db.query(User).order_by(User.username).all())


@app.post("/users", dependencies=CSRF)
def create_user(
    request: Request,
    db: DB,
    user: User = Depends(admin_user),
    username: str = Form(...),
    password: str = Form(...),
    is_admin: str | None = Form(None),
):
    username = username.strip()[:100]
    error = None
    if len(password) < 10:
        error = "La password deve avere almeno 10 caratteri."
    elif not username or db.query(User).filter(User.username == username).first():
        error = "Nome utente vuoto o già esistente."
    if error:
        return render(request, "users.html", user, users=db.query(User).order_by(User.username).all(),
                      error=error, status_code=400)
    db.add(User(username=username, password_hash=hash_password(password), is_admin=_bool(is_admin)))
    db.commit()
    return RedirectResponse("/users", status_code=303)


@app.post("/users/{user_id}/delete", dependencies=CSRF)
def delete_user(user_id: int, db: DB, user: User = Depends(admin_user)):
    if user_id == user.id:
        raise HTTPException(400, "Non puoi eliminare il tuo utente")
    target = db.get(User, user_id)
    if target:
        db.delete(target)
        db.commit()
    return RedirectResponse("/users", status_code=303)


@app.get("/account", response_class=HTMLResponse)
def account_page(request: Request, user: CurrentUser, saved: int = 0):
    return render(request, "account.html", user, saved=saved)


@app.post("/account/password", dependencies=CSRF)
def change_password(
    request: Request,
    user: CurrentUser,
    db: DB,
    current: str = Form(...),
    new: str = Form(...),
):
    if not verify_password(current, user.password_hash) or len(new) < 10:
        return render(request, "account.html", user, status_code=400,
                      error="Password attuale errata o nuova password troppo corta (min 10 caratteri).")
    user.password_hash = hash_password(new)
    db.commit()
    return RedirectResponse("/account?saved=1", status_code=303)
