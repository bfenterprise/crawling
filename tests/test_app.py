import io
import re
import time

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.main import app

from .site import TestSite


def _csrf(client, path="/"):
    html = client.get(path).text
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)


@pytest.fixture()
def client():
    with TestClient(app) as c:
        token = _csrf(c, "/login")
        r = c.post("/login", data={"username": "admin", "password": "password-di-test-123", "csrf_token": token})
        assert r.status_code in (200, 303)
        yield c


def _run_crawl(client, url, client_name="Cliente Test", **extra):
    token = _csrf(client)
    data = {"url": url, "new_client": client_name, "csrf_token": token, "respect_robots": "on",
            "use_sitemaps": "on", "max_pages": "500", "concurrency": "4", **extra}
    r = client.post("/crawls", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    crawl_id = int(r.headers["location"].rsplit("/", 1)[1])
    for _ in range(300):
        st = client.get(f"/api/crawls/{crawl_id}/status").json()
        if not st["active"]:
            break
        time.sleep(0.1)
    assert st["status"] == "completed", st
    return crawl_id, st


def test_requires_login():
    with TestClient(app) as c:
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        assert c.get("/api/crawls/1/status").status_code == 401


def test_csrf_required(client):
    r = client.post("/clients", data={"name": "x"})
    assert r.status_code == 403


def test_crawl_and_excel(client):
    with TestSite() as site:
        crawl_id, st = _run_crawl(client, site.base + "/")
    summary = st["summary"]
    assert summary["issues"]["client_errors"] == 1
    assert summary["issues"]["title_duplicate"] == 2
    assert summary["issues"]["orphans"] == 1

    assert client.get(f"/crawls/{crawl_id}").status_code == 200
    r = client.get(f"/crawls/{crawl_id}/download")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    names = wb.sheetnames
    assert names[0] == "Riepilogo" and names[1] == "Tutte le URL"
    for expected in ["Title mancanti", "Title duplicati", "Title troppo lunghi", "Description mancanti",
                     "Description duplicate", "Description troppo lunghe", "H1 mancanti", "Errori 4xx",
                     "Errori 5xx", "Catene di redirect", "Non indicizzabili", "Pagine orfane"]:
        assert expected in names
    ws = wb["Tutte le URL"]
    assert ws.freeze_panes == "B2"
    assert ws.auto_filter.ref.startswith("A1:")
    headers = [c.value for c in ws[1]]
    assert headers[0] == "URL" and "Inlink ricevuti" in headers and "In sitemap" in headers
    urls = [row[0].value for row in ws.iter_rows(min_row=2)]
    assert site.base + "/" in urls
    chains = wb["Catene di redirect"]
    assert chains.max_row >= 3  # intestazione + redir1 + loop
    assert wb["Pagine orfane"]["A2"].value == site.base + "/orphan"


def test_stop_and_compare(client):
    with TestSite() as site:
        a, _ = _run_crawl(client, site.base + "/", client_name="Confronto")
        b, _ = _run_crawl(client, site.base + "/", client_name="Confronto", max_pages="5")
    r = client.get(f"/compare?a={a}&b={b}")
    assert r.status_code == 200 and "URL rimosse" in r.text
    r = client.get(f"/compare/download?a={b}&b={a}")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Riepilogo", "Metriche", "URL nuove", "URL rimosse", "Modifiche"]
    assert wb["URL rimosse"].max_row > 1


def test_users_admin(client):
    token = _csrf(client, "/users")
    r = client.post("/users", data={"username": "mario", "password": "corta", "csrf_token": token})
    assert r.status_code == 400
    r = client.post("/users", data={"username": "mario", "password": "una-password-lunga", "csrf_token": token},
                    follow_redirects=False)
    assert r.status_code == 303


def test_account_page(client):
    assert client.get("/account").status_code == 200
    token = _csrf(client, "/account")
    r = client.post("/account/password", data={"current": "sbagliata", "new": "nuova-password-lunga", "csrf_token": token})
    assert r.status_code == 400
