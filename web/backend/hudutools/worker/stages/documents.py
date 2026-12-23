"""Documents become articles: first empty ones, so links resolve, then the text with images and links."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import lxml.html

from ..content import article_images, is_blank, load_image, parse, render
from ..engine import Context, ItemProblem, Stage
from ..export import open_export
from ..http import ApiError
from ..hudu import path_of
from ..text import clean, norm
from .entities import links_of

STUB = "<p>Migration in progress</p>"


def documents_in_scope(ctx: Context) -> list[dict[str, str]]:
    """documents.csv rows of migrated organizations, with organization_id filled in."""
    def load() -> list[dict[str, str]]:
        ids: dict[str, list[str]] = {}
        orgs = ctx.store.raw("organizations")
        known = {o["id"] for o in orgs}
        for o in orgs:
            ids.setdefault(norm(o["attributes"]["name"]), []).append(o["id"])
        rows = []
        for r in open_export(ctx).rows("documents.csv"):
            named = ids.get(norm(r.get("organization")), [])
            org = r.get("organization_id") or (named[0] if len(named) == 1 else "")
            if org in known or (not org and (named or not ctx.options.organization_ids)):
                rows.append({**r, "organization_id": org})
        return rows
    return ctx.once("documents", load)


def article_stubs(ctx: Context, stage: Stage) -> None:
    export = open_export(ctx)
    folders = export.document_folders()
    known = ctx.hudu.list_all("articles", 100)
    index: dict[tuple[int | None, str], list[dict[str, Any]]] = {}
    for a in known.values():
        index.setdefault((a.get("company_id"), norm(a["name"])), []).append(a)
    claimed = {i.hudu_id for i in ctx.store.items("documents")}
    lock = threading.Lock()
    tree = Folders(ctx)
    internal = norm(ctx.options.internal_organization)

    def work(doc: dict[str, str]) -> str:
        previous = ctx.store.item("documents", doc["id"])
        if previous and (previous.hudu_id in known or ctx.hudu.exists("articles", previous.hudu_id)):
            return "matched"
        if previous:
            ctx.store.drop("documents", doc["id"])
        if not doc["organization_id"]:
            raise ItemProblem("More than one IT Glue organization has this name, or none", "Move this document by hand", kind="no company")
        owner = ctx.store.item("organizations", doc["organization_id"])
        if not owner:
            raise ItemProblem("Its organization was not migrated", "Fix the company first, then start again", kind="no company")
        global_kb = ctx.options.internal_docs_to_global_kb and internal and norm(doc.get("organization")) == internal
        company = None if global_kb else owner.hudu_id
        name = clean(doc["name"]) or doc["locator"]
        folder = folders.get(doc.get("locator", ""))
        extra = {"locator": doc.get("locator"), "organization_id": doc["organization_id"], "folder": str(folder.relative_to(export.root)) if folder else None}
        with lock:
            same = [a for a in index.get((company, norm(name)), []) if a["id"] not in claimed]
            if len(same) == 1:
                claimed.add(same[0]["id"])
        if len(same) == 1:
            ctx.store.put("documents", doc["id"], "Article", same[0]["id"], name, company_id=company, url=path_of(same[0].get("url")), origin="matched", **extra)
            return "matched"
        values: dict[str, Any] = {"name": name, "content": STUB}
        if company:
            values["company_id"] = company
        if folder and (names := export.folder_names(folder)):
            values["folder_id"] = tree.ensure(company, names)
        new = ctx.hudu.create("articles", "article", values)
        ctx.store.put("documents", doc["id"], "Article", new["id"], name, company_id=company, url=path_of(new.get("url")), **extra)
        return "created"
    ctx.each(stage, ctx.write_pool, documents_in_scope(ctx), work, name=lambda d: d["name"], company=lambda d: d.get("organization"))


class Folders:
    def __init__(self, ctx: Context) -> None:
        self.ctx, self.lock = ctx, threading.Lock()
        self.known = {(f.get("company_id"), f.get("parent_folder_id"), norm(f["name"])): f["id"] for f in ctx.hudu.list("folders")}

    def ensure(self, company: int | None, names: list[str]) -> int | None:
        parent = None
        with self.lock:
            for name in names:
                key = (company, parent, norm(name))
                if key not in self.known:
                    values = {"name": clean(name), "folder_type": "article", "company_id": company, "parent_folder_id": parent}
                    self.known[key] = self.ctx.hudu.create("folders", "folder", {k: v for k, v in values.items() if v is not None})["id"]
                parent = self.known[key]
        return parent


def html_file(folder: Path) -> Path | None:
    return next((p for p in sorted(folder.iterdir()) if p.is_file() and p.suffix.lower().startswith(".htm")), None) or next((p for p in sorted(folder.rglob("*.htm*")) if p.is_file()), None)


def article_content(ctx: Context, stage: Stage) -> None:
    export, links = open_export(ctx), links_of(ctx)

    def work(doc: dict[str, str]) -> str:
        item = ctx.store.item("documents", doc["id"])
        if not item:
            raise ItemProblem("The article does not exist in Hudu yet", "See its other issue", kind="no article")
        if ctx.store.is_done("content:documents", doc["id"]):
            return "matched"
        current = ctx.hudu.get("articles", "article", item.hudu_id)
        if item.origin == "matched" and not is_blank(parse(current.get("content") or "<p></p>")) and STUB not in (current.get("content") or ""):
            ctx.store.mark_done("content:documents", doc["id"])
            raise ItemProblem("Hudu already had an article with this name and text. It was kept and the IT Glue text was not written over it",
                              "Compare both and copy over what is missing", severity="warning", kind="existing article kept")
        folder = export.root / item.extra["folder"] if item.extra.get("folder") else None
        page = html_file(folder) if folder else None
        if not page:
            raise ItemProblem("The export has no text for this document", "Copy it from IT Glue by hand", kind="document text missing")
        source = page.read_text(encoding="utf-8", errors="replace")
        body = parse(source) if source.strip() else lxml.html.fromstring("<body></body>")

        def upload(path: Path) -> str:
            key = f"image:{item.hudu_id}:{path.relative_to(export.root.resolve())}"
            if not (url := ctx.store.get(key)):
                url = ctx.hudu.public_photo(*load_image(path), item.hudu_id)
                ctx.store.set(key, url)
            return url

        def safe_upload(path: Path) -> str:
            try:
                return upload(path)
            except ApiError as exc:
                raise ValueError(f"Hudu did not accept the image: {exc}") from exc
        problems = article_images(body, page, export.root, links, safe_upload)
        missing = links.rewrite_tree(body)
        text = render(body)
        if is_blank(body):
            text = f"<p>Please see the attached file {clean(doc['name'])}</p>" if ctx.store.get(f"files:Article:{item.hudu_id}") else "<p>This document is empty in IT Glue</p>"
        ctx.hudu.update("articles", "article", item.hudu_id, {**{k: current[k] for k in ("folder_id", "company_id") if current.get(k)}, "name": item.name, "content": text})
        if missing:
            ctx.issue(stage.name, "links not found", "; ".join(missing), key=f"links-{doc['id']}", item=item.name, company=doc.get("organization"), severity="warning", action="Correct the links in Hudu",
                      hudu_url=ctx.shared["hudu_url"] + (item.url or ""))
        if problems:
            raise ItemProblem("The text was written, but not every image: " + "; ".join(problems), "Add the images in Hudu, or start again to retry them", kind="images missing")
        ctx.store.mark_done("content:documents", doc["id"])
        return "updated"
    ctx.each(stage, ctx.write_pool, documents_in_scope(ctx), work, name=lambda d: d["name"], company=lambda d: d.get("organization"))
