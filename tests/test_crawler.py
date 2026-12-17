import asyncio

import pytest

from app.crawler.engine import CrawlOptions, Crawler
from app.crawler.parser import parse_html
from app.crawler.urls import normalize_url

from .site import LONG_TITLE, TestSite


def test_normalize_url():
    assert normalize_url("HTTP://Example.COM:80/a b?x=1#frag") == "http://example.com/a%20b?x=1"
    assert normalize_url("../c", "https://example.com/a/b/") == "https://example.com/a/c"
    assert normalize_url("mailto:x@y.z") is None
    assert normalize_url("javascript:void(0)") is None
    assert normalize_url("https://example.com") == "https://example.com/"


def test_parse_html_basics():
    html = """<html lang="it"><head><title> Ciao  mondo </title>
    <meta name="description" content="desc"><meta property="og:image" content="/i.png"></head>
    <body><h1>Uno</h1><p>due tre</p><script>var a = 'non contare';</script>
    <div itemscope itemtype="https://schema.org/Product"></div><img src="a"><img src="b" alt=""></body></html>"""
    p = parse_html(html, "https://example.com/")
    assert p.title == "Ciao mondo"
    assert p.meta_description == "desc"
    assert p.h1 == ["Uno"]
    assert p.word_count == 3
    assert p.images_missing_alt == 1 and p.images_empty_alt == 1
    assert "Product" in p.structured_types and "Microdata" in p.structured_formats
    assert p.html_lang == "it"


async def _crawl(**kw):
    records = []

    async def sink(rec):
        records.append(rec)

    with TestSite() as site:
        opts = CrawlOptions.from_dict({"start_url": site.base + "/", "concurrency": 4, **kw})
        crawler = Crawler(opts, sink, allow_private=True)
        result = await crawler.run()
        hits = list(site.server.hits)
        base = site.base
    by_url = {r["url"]: r for r in records}
    for upd in result["updates"]:
        by_url[upd["url"]].update(upd)
    return base, by_url, result, hits


async def test_full_crawl():
    base, pages, result, hits = await _crawl()
    u = lambda p: base + p  # noqa: E731

    home = pages[u("/")]
    assert home["status_code"] == 200 and home["indexable"] is True
    assert home["title"] == "Home" and home["meta_description"] == "Descrizione della home"
    assert home["h1"] == "Benvenuti" and home["h1_count"] == 1 and home["h2_count"] == 1
    assert home["images_missing_alt"] == 1 and home["images_empty_alt"] == 1
    assert home["external_outlinks"] == 1
    assert "Organization" in home["structured_data_types"]
    assert home["og_title"] == "OG Home"
    assert home["hreflang_count"] == 1
    assert home["depth"] == 0 and home["in_sitemap"] is True

    assert pages[u("/a")]["title"] == LONG_TITLE
    assert pages[u("/a")]["depth"] == 1
    assert pages[u("/a")]["inlinks"] >= 2  # home + redirect + canonical non conta
    assert pages[u("/b")]["indexable"] is False and pages[u("/b")]["indexability_reason"] == "Noindex"
    assert pages[u("/b")]["h1_count"] == 2
    assert pages[u("/c")]["indexability_reason"] == "Canonicalizzata verso altra URL"
    assert pages[u("/c")]["depth"] == 2
    assert pages[u("/missing")]["status_code"] == 404
    assert u("/") in pages[u("/missing")]["inlink_sources"]
    assert pages[u("/error500")]["status_code"] == 500

    r1 = pages[u("/redir1")]
    assert r1["status_code"] == 301 and r1["redirect_url"] == u("/redir2")
    assert r1["redirect_hops"] == 2 and r1["redirect_final_url"] == u("/a") and r1["redirect_final_status"] == 200
    assert pages[u("/loop1")]["redirect_loop"] is True

    private = pages[u("/private/x")]
    assert private["blocked_by_robots"] is True and private.get("status_code") is None
    assert "/private/x" not in hits

    orphan = pages[u("/orphan")]
    assert orphan["is_orphan"] is True and orphan["depth"] is None and orphan["found_via"] == "Solo sitemap"
    assert u("/orphan-child") in pages  # scoperta a partire dalla pagina orfana
    assert pages[u("/doc.pdf")]["indexable"] is False  # X-Robots-Tag noindex
    assert result["sitemap_url_count"] == 5  # l'URL di un altro dominio è esclusa
    assert all(not url.startswith("https://external") for url in pages)


async def test_robots_can_be_ignored_and_limits():
    base, pages, _, hits = await _crawl(respect_robots=False, use_sitemaps=False, max_pages=6)
    assert len(pages) == 6
    if base + "/private/x" in pages:
        assert pages[base + "/private/x"]["status_code"] == 200


async def test_max_depth_zero():
    base, pages, _, _ = await _crawl(max_depth=0, use_sitemaps=False)
    assert list(pages) == [base + "/"]


async def test_stop_event():
    records = []

    async def sink(rec):
        records.append(rec)

    with TestSite() as site:
        stop = asyncio.Event()
        stop.set()
        opts = CrawlOptions.from_dict({"start_url": site.base + "/"})
        await Crawler(opts, sink, stop_event=stop, allow_private=True).run()
    assert records == []


async def test_private_networks_blocked_by_default():
    records = []

    async def sink(rec):
        records.append(rec)

    with TestSite() as site:
        opts = CrawlOptions.from_dict({"start_url": site.base + "/"})
        with pytest.raises(Exception):
            await Crawler(opts, sink, allow_private=False).run()


def _playwright_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        from app.config import settings

        with sync_playwright() as p:
            p.chromium.launch(args=["--no-sandbox"], executable_path=settings.chromium_executable).close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _playwright_available(), reason="Chromium per Playwright non installato")
async def test_js_rendering():
    records = []

    async def sink(rec):
        records.append(rec)

    with TestSite() as site:
        for render in (False, True):
            records.clear()
            opts = CrawlOptions.from_dict(
                {"start_url": site.base + "/js", "render_js": render, "use_sitemaps": False, "max_pages": 3}
            )
            await Crawler(opts, sink, allow_private=True).run()
            by_url = {r["url"]: r for r in records}
            js = by_url[site.base + "/js"]
            if render:
                assert js["rendered_js"] is True and js["h1"] == "Creato da JS"
                assert site.base + "/js-child" in by_url
            else:
                assert js["h1_count"] == 0
                assert site.base + "/js-child" not in by_url
