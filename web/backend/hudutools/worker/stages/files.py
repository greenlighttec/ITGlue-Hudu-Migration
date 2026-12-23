"""Attachments, files of upload fields, and SSL certificates."""
from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .. import layouts
from ..engine import Context, ItemProblem, Stage, StageFailed
from ..export import open_export
from ..hudu import field_key, path_of
from ..store import Item
from ..text import file_key, kind_of, norm
from .entities import company_name, display_name, itglue_url


class Uploads:
    """Never uploads the same file to the same item twice."""

    def __init__(self, ctx: Context) -> None:
        self.ctx, self.lock = ctx, threading.Lock()
        self.known = {self.key(u.get("uploadable_type"), u.get("uploadable_id"), u.get("name")): path_of(u.get("url")) for u in ctx.hudu.list("uploads")}

    @staticmethod
    def key(kind: Any, id: Any, name: Any) -> tuple[str, str, str]:
        return str(kind), str(id), str(name or "").lower()

    def put(self, item: Item, file: Path) -> tuple[str | None, bool]:
        key = self.key(item.hudu_type, item.hudu_id, file.name)
        with self.lock:
            if key in self.known:
                return self.known[key], False
        url = path_of(self.ctx.hudu.upload(item.hudu_type, item.hudu_id, file).get("url"))
        with self.lock:
            self.known[key] = url
        self.ctx.store.set(f"files:{item.hudu_type}:{item.hudu_id}", True)
        return url, True


def uploads(ctx: Context) -> Uploads:
    return ctx.once("uploads", lambda: Uploads(ctx))


def attachments(ctx: Context, stage: Stage) -> None:
    export = open_export(ctx)
    done = uploads(ctx)
    names = ctx.once("attachment_names", dict)

    def work(row: tuple[str, str, Path]) -> str:
        folder, itg_id, file = row
        kind = kind_of(folder) or "flexible_assets"
        item = ctx.store.item(kind, itg_id)
        if not item:
            raise ItemProblem("The item this file belongs to is not in Hudu", "Upload the file by hand if it is still needed", severity="warning", kind="no item for file")
        url, new = done.put(item, file)
        names[(kind, itg_id, file_key(file.name))] = url
        return "created" if new else "matched"
    ctx.each(stage, ctx.write_pool, export.attachment_files(), work, name=lambda r: r[2].name, key=lambda r: f"{r[0]}-{r[1]}-{r[2].name}")
    _attachment_links(ctx, stage)


def _attachment_links(ctx: Context, stage: Stage) -> None:
    """Text can link to an attachment by its IT Glue id. Asks IT Glue for those ids, only for items whose text has such links."""
    names = ctx.once("attachment_names", dict)
    export = open_export(ctx)
    marks = re.compile(r"/(?:attachments|files)/\d+")
    needed: list[tuple[str, str]] = []
    for item in ctx.store.items("documents"):
        folder = inside_folder(export.root, item)
        if folder and any(marks.search(p.read_text(encoding="utf-8", errors="replace")) for p in folder.glob("*.htm*")):
            needed.append(("documents", item.itg_id))
    needed += [("flexible_assets", a["id"]) for a in ctx.store.raw("flexible_assets") if marks.search(str([v for v in (a["attributes"].get("traits") or {}).values() if isinstance(v, str)]))]

    def fetch(row: tuple[str, str]) -> None:
        kind, itg_id = row
        for a in ctx.itglue.get(f"/{kind}/{itg_id}/relationships/attachments", **{"page[size]": 1000}).get("data") or []:
            name = a["attributes"].get("attachment-file-name") or a["attributes"].get("name") or ""
            if url := names.get((kind, itg_id, file_key(name))):
                ctx.store.set(f"attachment:{a['id']}", url)
    ctx.each(stage, ctx.read_pool, needed, fetch, name=lambda r: f"attachment links of {r[0]} {r[1]}", key=lambda r: f"links-{r[0]}-{r[1]}")


def inside_folder(root: Path, item: Item) -> Path | None:
    folder = root / item.extra["folder"] if item.extra.get("folder") else None
    return folder if folder and folder.is_dir() else None


def upload_fields(ctx: Context, stage: Stage) -> None:
    export = open_export(ctx)
    folders = export.upload_field_files()
    by_record: dict[str, list[Path]] = {}
    for _folder, itg_id, file in export.attachment_files():
        by_record.setdefault(itg_id, []).append(file)
    types = {t["id"]: t["attributes"]["name"] for t in ctx.store.raw("flexible_asset_types")}
    rows = []
    for a in ctx.store.raw("flexible_assets"):
        fields = {f["name-key"]: f for f in layouts.type_fields(ctx, a["attributes"]["flexible-asset-type-id"]) if f["kind"] == "Upload"}
        for key, value in (a["attributes"].get("traits") or {}).items():
            for one in value if isinstance(value, list) else [value]:
                if key in fields and isinstance(one, dict) and one.get("name"):
                    rows.append((a, fields[key]["name"], one))
    done = uploads(ctx)

    def work(row: tuple[dict[str, Any], str, dict[str, Any]]) -> str:
        asset, field, value = row
        item = ctx.store.item("flexible_assets", asset["id"])
        if not item:
            raise ItemProblem("The asset of this file is not in Hudu", "See its other issue", kind="no asset")
        folder = re.sub(r"[^a-z0-9]", "", f"{types.get(str(asset['attributes']['flexible-asset-type-id']), '')}{field}".lower())
        file = best_file(value, asset["id"], [*by_record.get(asset["id"], []), *folders.get(folder, [])])
        if not file:
            raise ItemProblem(f"The file {value['name']!r} of the field {field!r} was not found in the export", "Download it from IT Glue and add it in Hudu", kind="file not found")
        url, new = done.put(item, file)
        if (m := re.search(r"/files/(\d+)", urlsplit(str(value.get("url"))).path)) and url:
            ctx.store.set(f"attachment:{m[1]}", url)
        return "created" if new else "matched"
    ctx.each(stage, ctx.write_pool, rows, work, name=lambda r: f"{display_name(r[0])}: {r[2]['name']}", key=lambda r: f"{r[0]['id']}-{field_key(r[1])}-{r[2]['name']}",
             company=lambda r: company_name(r[0]), url=lambda r: itglue_url(r[0]))


def best_file(value: dict[str, Any], record_id: str, files: list[Path]) -> Path | None:
    """The exported file of an upload field. Needs the same name (allowing for what the export changes in names) and, when several
    match, something that ties the file to this record. Without a clear winner nothing is chosen."""
    wanted = unquote(str(value["name"]))
    file_id = (m := re.search(r"/files/(\d+)", str(value.get("url")))) and m[1]
    size = int(value["size"]) if str(value.get("size") or "").isdigit() else None
    scored: list[tuple[int, Path]] = []
    for f in dict.fromkeys(files):
        if f.name.lower() == wanted.lower():
            score = 10
        elif file_key(f.name) == file_key(wanted):
            score = 9
        elif file_key(f.name, stem=True) == file_key(wanted, stem=True):
            score = 7
        else:
            continue
        score += 40 if record_id in f.parts else 0
        score += 40 if file_id and f.name.startswith(f"{file_id}-") else 0
        score += 20 if size is not None and f.stat().st_size == size else 0
        scored.append((score, f))
    scored.sort(key=lambda s: -s[0])
    if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    return scored[0][1]


def certificates(ctx: Context, stage: Stage) -> None:
    """SSL certificates of the export, into the layout of HuduCertificateBot (https://github.com/JohnDuprey/HuduCertificateBot)."""
    export = open_export(ctx)
    files = [p for p in export.root.iterdir() if p.suffix.lower() == ".csv" and "ssl" in p.name.lower()]
    rows = export.rows(files[0].name) if len(files) == 1 else []
    if len(files) > 1:
        raise StageFailed(f"The export has several SSL lists: {', '.join(p.name for p in files)}")
    if not rows:
        return
    layout = next((x for x in layouts.load(ctx) if norm(x["name"]) == norm(ctx.options.ssl_layout)), None)
    if not layout:
        ctx.issue(stage.name, "layout missing", f"{len(rows)} certificates were not migrated: Hudu has no layout named {ctx.options.ssl_layout!r}", key="layout", severity="warning",
                  action="Install HuduCertificateBot, which creates the layout, then start again")
        stage.count("total", len(rows))
        stage.count("skipped", len(rows))
        stage.count("done", len(rows))
        return
    labels = {field_key(f["label"]): f["label"] for f in layout["fields"] if f.get("label")}
    if "certificate" not in labels:
        raise StageFailed(f"The layout {layout['name']!r} has no Certificate field")
    orgs: dict[str, list[str]] = {}
    for o in ctx.store.raw("organizations"):
        orgs.setdefault(norm(o["attributes"]["name"]), []).append(o["id"])
    sites: dict[int, list[str]] = {}
    for w in ctx.hudu.list("websites"):
        sites.setdefault(w["company_id"], []).append(w["name"].lower())
    present = {(a["company_id"], norm(a["name"])) for a in ctx.hudu.list("assets", asset_layout_id=layout["id"])}
    lock = threading.Lock()

    def work(row: dict[str, str]) -> str:
        named = [row["organization_id"]] if row.get("organization_id") else orgs.get(norm(row.get("organization")), [])
        company = ctx.store.item("organizations", named[0]) if len(named) == 1 else None
        if not company:
            if ctx.options.organization_ids:
                return "skipped"
            raise ItemProblem("The company of this certificate is not clear", "Add the certificate by hand", severity="warning", kind="no company")
        name, host = row.get("name", "").strip(), row.get("host", "").strip()
        label = name or host
        if not label:
            return "skipped"
        if any(x and x.lower() in site for site in sites.get(company.hudu_id, []) for x in (name, host)):
            return "matched"  # the website already watches this certificate
        with lock:
            if {(company.hudu_id, norm(x)) for x in (name, host) if x} & present:
                return "matched"
            present.add((company.hudu_id, norm(label)))
        values = {"certificate": row.get("certificate"), "notes": row.get("notes"), "enable_https_check": "true" if host else None}
        ctx.hudu.create_asset(company.hudu_id, layout["id"], label, {labels[k]: v for k, v in values.items() if v and k in labels})
        return "created"
    ctx.each(stage, ctx.write_pool, rows, work, name=lambda r: r.get("name") or r.get("host") or "certificate", key=lambda r: f"{r.get('organization')}-{r.get('id') or r.get('name') or r.get('host')}",
             company=lambda r: r.get("organization"))


