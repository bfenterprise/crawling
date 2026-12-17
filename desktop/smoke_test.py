"""Prova automatica dell'eseguibile: avvio, scansione con rendering JS, download Excel.

Uso: python desktop/smoke_test.py percorso/SEO-Crawler(.exe)
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.site import TestSite  # noqa: E402

PORT = 8799
BASE = f"http://127.0.0.1:{PORT}"


def main(exe: str) -> None:
    env = dict(os.environ, PORT=str(PORT), LOCALAPPDATA=tempfile.mkdtemp(), XDG_DATA_HOME=tempfile.mkdtemp())
    proc = subprocess.Popen([exe, "--no-browser"], env=env)
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    try:
        for _ in range(120):
            try:
                opener.open(BASE + "/healthz", timeout=2)
                break
            except Exception:
                time.sleep(1)
        else:
            raise SystemExit("L'app non si è avviata")
        html = opener.open(BASE + "/").read().decode()
        token = re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)
        with TestSite() as site:
            data = urllib.parse.urlencode({
                "url": site.base + "/", "new_client": "Smoke", "csrf_token": token, "respect_robots": "on",
                "use_sitemaps": "on", "render_js": "on", "max_pages": "100",
            }).encode()
            resp = opener.open(BASE + "/crawls", data=data)
            crawl_id = resp.geturl().rstrip("/").rsplit("/", 1)[1]
            for _ in range(180):
                st = json.load(opener.open(f"{BASE}/api/crawls/{crawl_id}/status"))
                if not st["active"]:
                    break
                time.sleep(1)
        print(json.dumps({k: st[k] for k in ("status", "error")}))
        assert st["status"] == "completed", st
        assert st["summary"]["overview"]["total"] >= 15, st["summary"]
        xlsx = opener.open(f"{BASE}/crawls/{crawl_id}/download").read()
        assert xlsx[:2] == b"PK" and len(xlsx) > 10000
        from openpyxl import load_workbook
        import io

        ws = load_workbook(io.BytesIO(xlsx))["Tutte le URL"]
        headers = [c.value for c in ws[1]]
        col = headers.index("Rendering JS")
        rendered = sum(1 for r in ws.iter_rows(min_row=2) if r[col].value == "Sì")
        print("pagine renderizzate con JS:", rendered)
        assert rendered > 0, "rendering JS non riuscito"
        print("OK")
    finally:
        proc.terminate()


if __name__ == "__main__":
    main(sys.argv[1])
