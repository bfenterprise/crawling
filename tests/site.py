"""Piccolo sito di prova servito in locale per i test."""
from __future__ import annotations

import gzip
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def page(title, body, head="", desc=None):
    d = f'<meta name="description" content="{desc}">' if desc is not None else ""
    return f"<!DOCTYPE html><html lang='it'><head><title>{title}</title>{d}{head}</head><body>{body}</body></html>"


LONG_TITLE = "Questo è un title decisamente troppo lungo per essere mostrato per intero nei risultati di Google"

PAGES = {
    "/": page(
        "Home", 
        """<h1>Benvenuti</h1><h2>Sezione</h2><p>Testo di prova con alcune parole.</p>
        <a href="/a">A</a> <a href="b">B</a> <a href="/missing">rotto</a> <a href="/redir1">vecchio</a>
        <a href="/private/x">privata</a> <a href="https://external.example.org/">esterno</a>
        <a href="/error500">errore</a> <a href="/dup1">d1</a> <a href="/dup2">d2</a> <a href="/doc.pdf">pdf</a>
        <a href="mailto:info@example.com">mail</a> <a href="#top">top</a>
        <img src="/x.png"><img src="/y.png" alt="ok"><img src="/z.png" alt="">
        <script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"Organization"},{"@type":"WebSite"}]}</script>""",
        head="""<link rel="canonical" href="/"><meta property="og:title" content="OG Home">
        <link rel="alternate" hreflang="en" href="/en/"><meta name="robots" content="index, follow">""",
        desc="Descrizione della home",
    ),
    "/a": page(LONG_TITLE, "<h1>A</h1><p>uno due tre</p><a href='/c'>C</a>"),
    "/b": page("B", "<h1>B1</h1><h1>B2</h1>", head='<meta name="robots" content="noindex">', desc="Desc B"),
    "/c": page("C", "<h1>C</h1><a href='/loop1'>loop</a>", head='<link rel="canonical" href="/a">', desc="Desc C"),
    "/dup1": page("Titolo doppio", "<h1>D1</h1>", desc="Descrizione doppia"),
    "/dup2": page("Titolo doppio", "<h1>D2</h1>", desc="Descrizione doppia"),
    "/orphan": page("Orfana", "<h1>Orfana</h1><a href='/orphan-child'>figlia</a>", desc="Orfana"),
    "/orphan-child": page("Figlia orfana", "<h1>Figlia</h1>", desc="Figlia"),
    "/private/x": page("Privata", "<h1>Privata</h1>", desc="Privata"),
    "/js": page("JS", "<div id='app'></div><script>document.getElementById('app').innerHTML='<h1>Creato da JS</h1><a href=\"/js-child\">x</a>'</script>", desc="JS"),
    "/js-child": page("JS child", "<h1>Figlia JS</h1>", desc="JS child"),
}
REDIRECTS = {"/redir1": "/redir2", "/redir2": "/a", "/loop1": "/loop2", "/loop2": "/loop1"}

ROBOTS = "User-agent: *\nDisallow: /private/\nSitemap: {base}/sitemap_index.xml\n"
SITEMAP_INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>{base}/sitemap-pages.xml.gz</loc></sitemap></sitemapindex>"""
SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>{base}/</loc></url><url><loc>{base}/a</loc></url><url><loc>{base}/b</loc></url>
<url><loc>{base}/orphan</loc></url><url><loc>{base}/redir1</loc></url>
<url><loc>https://other-domain.example/x</loc></url></urlset>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silenzioso
        pass

    def _send(self, status, body=b"", ctype="text/html; charset=utf-8", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        base = f"http://{self.headers['Host']}"
        path = self.path.split("?")[0]
        self.server.hits.append(path)
        if path == "/robots.txt":
            return self._send(200, ROBOTS.format(base=base).encode(), "text/plain")
        if path == "/sitemap_index.xml":
            return self._send(200, SITEMAP_INDEX.format(base=base).encode(), "application/xml")
        if path == "/sitemap-pages.xml.gz":
            return self._send(200, gzip.compress(SITEMAP.format(base=base).encode()), "application/x-gzip")
        if path in REDIRECTS:
            return self._send(301, b"", headers={"Location": REDIRECTS[path]})
        if path == "/error500":
            return self._send(500, b"<h1>errore</h1>")
        if path == "/doc.pdf":
            return self._send(200, b"%PDF-1.4 fake", "application/pdf", {"X-Robots-Tag": "noindex"})
        if path in PAGES:
            return self._send(200, PAGES[path].encode())
        return self._send(404, page("Non trovata", "<h1>404</h1>").encode())


class TestSite:
    def __enter__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.hits = []
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
