"""Estrazione dei dati SEO da una pagina HTML."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import lxml.html
from lxml import etree

from .urls import normalize_url

_WS = re.compile(r"\s+")
_WORD = re.compile(r"\w+", re.UNICODE)
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([a-zA-Z0-9_\-]+)""", re.I)
_NON_CONTENT_TAGS = ("script", "style", "noscript", "template", "svg", "iframe", "head")


def clean(text: str | None) -> str:
    return _WS.sub(" ", text or "").strip()


def decode_html(body: bytes, content_type: str | None) -> str:
    charset = None
    if content_type and "charset=" in content_type.lower():
        charset = content_type.lower().split("charset=")[-1].split(";")[0].strip().strip("\"'")
    if not charset:
        m = _META_CHARSET.search(body[:4096])
        if m:
            charset = m.group(1).decode("ascii", "ignore")
    for enc in (charset, "utf-8"):
        if not enc:
            continue
        try:
            return body.decode(enc, errors="replace")
        except LookupError:
            continue
    return body.decode("utf-8", errors="replace")


@dataclass
class ParsedPage:
    title: str | None = None
    title_count: int = 0
    meta_description: str | None = None
    meta_robots: str | None = None
    canonical: str | None = None
    hreflang: list[str] = field(default_factory=list)
    html_lang: str | None = None
    h1: list[str] = field(default_factory=list)
    h2: list[str] = field(default_factory=list)
    word_count: int = 0
    links: list[tuple[str, bool]] = field(default_factory=list)  # (url assoluto, nofollow)
    images_count: int = 0
    images_missing_alt: int = 0
    images_empty_alt: int = 0
    og: dict[str, str] = field(default_factory=dict)
    structured_types: list[str] = field(default_factory=list)
    structured_formats: list[str] = field(default_factory=list)
    base_url: str | None = None


def _collect_jsonld_types(node: Any, out: list[str]) -> None:
    if isinstance(node, dict):
        t = node.get("@type")
        if isinstance(t, str):
            out.append(t)
        elif isinstance(t, list):
            out.extend(str(x) for x in t if isinstance(x, str))
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in node:
                _collect_jsonld_types(node[key], out)
    elif isinstance(node, list):
        for item in node:
            _collect_jsonld_types(item, out)


def _type_name(value: str) -> str:
    value = value.strip().rstrip("/")
    for sep in ("/", "#", ":"):
        if sep in value:
            value = value.rsplit(sep, 1)[-1]
    return value


def parse_html(html: str, url: str) -> ParsedPage:
    page = ParsedPage()
    if not html or not html.strip():
        return page
    try:
        doc = lxml.html.document_fromstring(html)
    except (etree.ParserError, ValueError):
        try:
            doc = lxml.html.document_fromstring(html.encode("utf-8", "replace"))
        except Exception:
            return page

    base = url
    base_el = doc.find(".//base[@href]")
    if base_el is not None:
        base = normalize_url(base_el.get("href"), url) or url
    page.base_url = base

    root = doc.getroottree().getroot()
    page.html_lang = (root.get("lang") or root.get("xml:lang") or "").strip() or None

    titles = [t for t in doc.iter("title") if not _inside_svg(t)]
    page.title_count = len(titles)
    if titles:
        page.title = clean(titles[0].text_content())

    robots_values: list[str] = []
    for meta in doc.iter("meta"):
        name = (meta.get("name") or "").strip().lower()
        prop = (meta.get("property") or "").strip().lower()
        content = clean(meta.get("content"))
        if name == "description" and page.meta_description is None:
            page.meta_description = content
        elif name in ("robots", "googlebot") and content:
            robots_values.append(content if name == "robots" else f"googlebot: {content}")
        if prop.startswith("og:") and prop not in page.og:
            page.og[prop] = content
    if robots_values:
        page.meta_robots = "; ".join(robots_values)

    for link in doc.iter("link"):
        rel = (link.get("rel") or "").lower().split()
        href = link.get("href")
        if "canonical" in rel and page.canonical is None and href:
            page.canonical = normalize_url(href, base) or href.strip()
        if "alternate" in rel and link.get("hreflang") and href:
            target = normalize_url(href, base) or href.strip()
            page.hreflang.append(f"{link.get('hreflang').strip()}: {target}")

    page.h1 = [clean(h.text_content()) for h in doc.iter("h1")]
    page.h2 = [clean(h.text_content()) for h in doc.iter("h2")]

    for a in doc.iter("a", "area"):
        href = a.get("href")
        target = normalize_url(href, base)
        if target:
            nofollow = "nofollow" in (a.get("rel") or "").lower()
            page.links.append((target, nofollow))

    for img in doc.iter("img"):
        page.images_count += 1
        alt = img.get("alt")
        if alt is None:
            page.images_missing_alt += 1
        elif not alt.strip():
            page.images_empty_alt += 1

    types: list[str] = []
    formats: list[str] = []
    for script in doc.iter("script"):
        if (script.get("type") or "").strip().lower() == "application/ld+json":
            if "JSON-LD" not in formats:
                formats.append("JSON-LD")
            try:
                _collect_jsonld_types(json.loads(script.text or "", strict=False), types)
            except (ValueError, TypeError):
                types.append("JSON-LD non valido")
    microdata = [el.get("itemtype") for el in doc.xpath("//*[@itemtype]")]
    if microdata:
        formats.append("Microdata")
        for value in microdata:
            types.extend(_type_name(v) for v in value.split() if v.strip())
    rdfa = [el.get("typeof") for el in doc.xpath("//*[@typeof]")]
    if rdfa:
        formats.append("RDFa")
        for value in rdfa:
            types.extend(_type_name(v) for v in value.split() if v.strip())
    page.structured_types = list(dict.fromkeys(t for t in types if t))
    page.structured_formats = formats

    page.word_count = _word_count(doc)
    return page


def _inside_svg(el) -> bool:
    parent = el.getparent()
    while parent is not None:
        if parent.tag == "svg":
            return True
        parent = parent.getparent()
    return False


def _word_count(doc) -> int:
    body = doc.find("body")
    if body is None:
        return 0
    # lavora su una copia per non alterare l'albero originale
    body = lxml.html.fromstring(lxml.html.tostring(body))
    for el in list(body.iter(*_NON_CONTENT_TAGS)):
        if el.getparent() is not None:
            el.drop_tree()  # conserva il testo che segue l'elemento (tail)
    for el in body.iter():
        # separa il testo di blocchi adiacenti ("<p>uno</p><p>due</p>")
        if isinstance(el.tag, str):
            el.tail = " " + (el.tail or "")
    return len(_WORD.findall(body.text_content()))
