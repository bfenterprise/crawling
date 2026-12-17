"""Autenticazione: hash delle password (scrypt), sessione e protezione CSRF."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .config import settings
from .db import SessionLocal, User

_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return "scrypt${}${}".format(base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        _algo, salt_b64, digest_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
    except ValueError:
        return False
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=len(expected))
    return hmac.compare_digest(digest, expected)


def ensure_admin() -> None:
    """Crea l'utente admin al primo avvio se ADMIN_PASSWORD è impostata."""
    if not settings.admin_password:
        return
    with SessionLocal() as db:
        if db.query(User).filter(User.username == settings.admin_username).first() is None:
            db.add(User(username=settings.admin_username, password_hash=hash_password(settings.admin_password),
                        is_admin=True))
            db.commit()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class LoginRequired(Exception):
    pass


DESKTOP_USERNAME = "locale"


def _desktop_user(db: Session) -> User:
    user = db.query(User).filter(User.username == DESKTOP_USERNAME).first()
    if user is None:
        user = User(username=DESKTOP_USERNAME, password_hash=hash_password(secrets.token_urlsafe(32)), is_admin=True)
        db.add(user)
        db.commit()
    return user


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    if settings.desktop_mode:
        user = _desktop_user(db)
        request.session["uid"] = user.id
        return user
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if user is None:
        raise LoginRequired()
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Solo per amministratori")
    return user


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(24)
        request.session["csrf"] = token
    return token


async def verify_csrf(request: Request) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    sent = request.headers.get("x-csrf-token")
    if not sent:
        form = await request.form()
        sent = form.get("csrf_token")
    expected = request.session.get("csrf")
    if not expected or not sent or not hmac.compare_digest(str(sent), expected):
        raise HTTPException(status_code=403, detail="Token CSRF non valido: ricarica la pagina e riprova.")
