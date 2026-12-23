"""Rewrites IT Glue links and images inside HTML and text."""
from __future__ import annotations

import io
import re
import warnings
from collections.abc import Callable
from pathlib import Path
from urllib.parse import unquote, urlsplit

import lxml.html
from lxml import etree
from PIL import Image, UnidentifiedImageError

from .store import Store

ITGLUE_HOST = r"[a-z0-9-]+(?:\.[a-z0-9-]+)?\.itglue\.com"
KEEP_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif"}
MAX_IMAGE_PIXELS = 100_000_000
_SECTIONS = {"docs": "documents", "passwords": "passwords", "configurations": "configurations", "contacts": "contacts", "locations": "locations", "domains": "domains"}


class Links:
    """Finds the Hudu address of an IT Glue address."""

    def __init__(self, store: Store, hudu_base: str, extra_hosts: list[str]) -> None:
        self.store, self.hudu_base = store, hudu_base
        hosts = "|".join([ITGLUE_HOST, *(re.escape(h.strip().lower().removeprefix("https://").strip("/")) for h in extra_hosts if h.strip())])
        self.host = re.compile(rf"(?:{hosts})$", re.I)
        self.in_text = re.compile(rf"https?://(?:{hosts})/[^\s<>\"')\]]+", re.I)
        self.locators = {i.extra.get("locator"): i for i in store.items("documents") if i.extra.get("locator")}

    def is_itglue(self, url: str) -> bool:
        parts = urlsplit(url)
        return bool(parts.hostname and self.host.match(parts.hostname))

    def target(self, url: str) -> str | None:
        """Host-free Hudu address for an IT Glue URL (or a root-relative one), or None when it is unknown."""
        parts = urlsplit(url)
        if parts.hostname and not self.is_itglue(url):
            return None
        path = unquote(parts.path)
        if m := re.search(r"/attachments/(\d+)", path) or re.search(r"/files/(\d+)", path):
            if found := self.store.get(f"attachment:{m[1]}"):
                return found
        if m := re.match(r"/(DOC-\d+-\d+)", path):
            item = self.locators.get(m[1])
        elif m := re.match(r"/\d+/assets/(?:.*?/)?(?:records/)?(\d+)(?:/|$)", path):
            item = self.store.item("flexible_assets", m[1])
        elif m := re.match(r"/\d+/([a-z]+)/(?:.*/)?(\d+)", path):
            item = self.store.item(_SECTIONS[m[1]], m[2]) if m[1] in _SECTIONS else None
        elif m := re.match(r"/(\d+)/?$", path):
            item = self.store.item("organizations", m[1])
        else:
            item = None
        return item.url if item else None

    def rewrite_text(self, text: str) -> tuple[str, list[str]]:
        """Plain text gets full addresses. Returns the text and the links left as they were."""
        missing: list[str] = []

        def swap(m: re.Match[str]) -> str:
            url = m[0].rstrip(".,;")
            found = self.target(url)
            if not found:
                missing.append(url)
                return m[0]
            return self.hudu_base + found + m[0][len(url):]
        return self.in_text.sub(swap, text), missing

    def rewrite_html(self, source: str) -> tuple[str, list[str]]:
        if "itglue" not in source.lower() and "/DOC-" not in source and not self.in_text.search(source):
            return source, []
        root = parse(source)
        missing = self.rewrite_tree(root)
        return render(root), missing

    def rewrite_tree(self, root: lxml.html.HtmlElement) -> list[str]:
        missing: list[str] = []
        for a in root.iter("a"):
            href = (a.get("href") or "").strip()
            if self.is_itglue(href) or re.match(r"/(DOC-\d|\d+/(docs|passwords|configurations|assets|contacts|locations|domains)/|attachments/\d)", href):
                found = self.target(href)
                if found:
                    if (a.text or "").strip() == href:
                        a.text = found
                    a.set("href", found)
                else:
                    missing.append(href)
        return missing


def parse(source: str) -> lxml.html.HtmlElement:
    source = source.replace("\xa0", " ").replace("\x00", "")
    if "<body" not in source.lower():
        source = f"<html><body>{source}</body></html>"
    doc = lxml.html.document_fromstring(source.encode(), parser=lxml.html.HTMLParser(encoding="utf-8"))
    etree.strip_elements(doc, "script", "style", with_tail=False)
    body = doc.find("body")
    return body if body is not None else doc


def render(body: lxml.html.HtmlElement) -> str:
    inner = (body.text or "") and _escape(body.text)
    return inner + "".join(etree.tostring(child, encoding="unicode", method="html") for child in body)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def is_blank(body: lxml.html.HtmlElement) -> bool:
    return not body.text_content().strip() and next(body.iter("img", "iframe", "video"), None) is None


def load_image(path: Path) -> tuple[str, bytes, str]:
    """Returns name, bytes and type in a format Hudu shows. Raises ValueError when the file is not a usable image."""
    data = path.read_bytes()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise ValueError("the image is too large")
                kind = image.format or ""
                stem = re.sub(r"[^A-Za-z0-9._-]+", "-", path.stem) or "image"
                if kind in KEEP_FORMATS:
                    return f"{stem}.{kind.lower().replace('jpeg', 'jpg')}", data, KEEP_FORMATS[kind]
                out = io.BytesIO()
                image.convert("RGBA").save(out, "PNG")
                return f"{stem}.png", out.getvalue(), "image/png"
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("the file is not an image that can be read") from exc


def inside(base: Path, relative: str) -> Path | None:
    """The file at `relative`, unless it leaves the export folder."""
    try:
        path = (base / relative).resolve()
    except (OSError, ValueError):
        return None
    return path if path.is_file() else None


def article_images(body: lxml.html.HtmlElement, html_file: Path, export: Path, links: Links, upload: Callable[[Path], str]) -> list[str]:
    """Uploads the images of an article and points <img> at them. Returns the problems."""
    problems: list[str] = []
    folder = html_file.parent
    for img in body.iter("img"):
        src = (img.get("src") or "").strip()
        if not src or src.startswith("data:"):
            continue
        absolute = bool(urlsplit(src).scheme or src.startswith("//"))
        if absolute and not links.is_itglue(src):
            continue  # hosted elsewhere, still works
        candidates = [] if absolute else [img.get("data-src-original") or "", src]
        found = next((p for c in candidates if c and (p := inside(folder, unquote(c.split("?")[0]).replace("\\", "/")))), None)
        if not found and (m := re.search(r"/images/(\d+)", src)):
            found = next((p for p in sorted(folder.rglob(f"{m[1]}*")) if p.is_file()), None)
        if not found or not found.is_relative_to(export.resolve()):
            problems.append(f"image not in the export: {src[:200]}")
            continue
        try:
            img.set("src", upload(found))
            for extra in ("data-src-original", "srcset"):
                img.attrib.pop(extra, None)
        except ValueError as exc:
            problems.append(f"{found.name}: {exc}")
    return problems


__all__ = ["Links", "article_images", "inside", "is_blank", "load_image", "parse", "render"]
