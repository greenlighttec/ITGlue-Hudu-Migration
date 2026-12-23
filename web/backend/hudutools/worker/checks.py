"""Start checks. They run before every migration and change nothing in Hudu."""
from __future__ import annotations

import math
import os
import shutil
from typing import Any

from . import layouts
from .cloud import CloudError
from .engine import Context, ItemProblem, Stage
from .http import ApiError
from .hudu import field_key
from .stages import read
from .stages.entities import hudu_companies
from .text import norm, unique_names

COUNTED = {"configurations": "configurations", "contacts": "contacts", "locations": "locations", "websites": "domains", "passwords": "passwords"}


def run_checks(ctx: Context, stage: Stage) -> bool:
    """Fills ctx.checks. True when nothing stands in the way of starting."""
    results: list[dict[str, Any]] = []
    choices: list[dict[str, Any]] = []
    ctx.checks = {"items": results, "layouts": choices, "ready": False}

    def add(id: str, title: str, status: str, message: str, details: list[str] | None = None) -> None:
        results.append({"id": id, "title": title, "status": status, "message": message, "details": (details or [])[:200]})
        stage.count("done")

    def guarded(id: str, title: str, work: Any) -> bool:
        try:
            work()
            return True
        except (ApiError, ItemProblem) as exc:
            add(id, title, "error", str(exc))
            return False

    o = ctx.options
    stage.count("total", 7)
    add("backup", "Hudu backup", "ok" if o.backup_confirmed else "error", "You confirmed a current backup" if o.backup_confirmed else "Take a backup or snapshot of Hudu first")

    def hudu_key() -> None:
        version = ctx.hudu.version()
        problem = ctx.hudu.password_access_problem() if o.passwords or o.flexible_assets else None
        add("hudu", "Hudu API key", "error" if problem else "ok", problem or f"Connected to Hudu {version}")

    def itglue_key() -> None:
        passwords = ctx.itglue.can_read_passwords()
        ctx.itglue.get("/exports", **{"page[size]": 1})
        if passwords or not (o.passwords or o.flexible_assets):
            add("itglue", "IT Glue API key", "ok", "Connected; passwords and exports can be read")
        else:
            add("itglue", "IT Glue API key", "warning", "The key has no password access. Passwords come from the export only; any it lacks will be reported")

    hudu_ok = guarded("hudu", "Hudu API key", hudu_key)
    itglue_ok = guarded("itglue", "IT Glue API key", itglue_key)
    if hudu_ok and itglue_ok:
        guarded("read", "Read IT Glue", lambda: (read.organizations(ctx, stage), read.types(ctx, stage)))
        if ctx.store.raw_count("organizations"):
            guarded("companies", "Company names", lambda: _companies(ctx, add))
            guarded("layouts", "Asset layouts", lambda: _layouts(ctx, add, choices))
            guarded("size", "Amount of data", lambda: _size(ctx, add))
        else:
            add("companies", "Company names", "error", "IT Glue returned none of the selected organizations")
    free = shutil.disk_usage(ctx.folder).free / 1024**3
    guarded("storage", "Storage", lambda: _storage(ctx, add, free))
    ready = not any(r["status"] in ("error", "choice") for r in results)
    ctx.checks["ready"] = ready
    return ready


def _storage(ctx: Context, add: Any, free: float) -> None:
    """Writes, reads back a part and deletes, the way the export is handled later."""
    data = os.urandom(4096)
    try:
        ctx.files.put("check/file", data)
        same = ctx.files.get("check/file", 1000, 2000) == data[1000:2000]
        ctx.files.delete("check")
    except CloudError as exc:
        add("storage", "Storage", "error", str(exc))
        return
    if not same:
        add("storage", "Storage", "error", "Storage returned other data than was written")
    else:
        add("storage", "Storage", "ok" if free > 2 else "warning", "The export can be stored and read" + ("" if free > 2 else f". Only {free:.1f} GB of working space: attachments larger than that will fail"))


def _companies(ctx: Context, add: Any) -> None:
    orgs = [(o["id"], o["attributes"]["name"]) for o in ctx.store.raw("organizations")]
    names = unique_names(orgs)
    hudu = {norm(c["name"]): c for c in hudu_companies(ctx)}
    ours = {i.itg_id for i in ctx.store.items("organizations")}
    archived = [n for i, n in names.items() if i not in ours and hudu.get(norm(n), {}).get("archived")]
    existing = [n for i, n in names.items() if i not in ours and norm(n) in hudu and n not in archived]
    renamed = [n for i, n in names.items() if n != unique_names([(i, dict(orgs)[i])])[i]] if len(orgs) < 20000 else []
    internal = ctx.options.internal_organization
    if ctx.options.internal_docs_to_global_kb and norm(internal) not in {norm(n) for _, n in orgs}:
        add("companies", "Company names", "error", f"The internal company {internal!r} is not among the selected IT Glue organizations")
    elif archived:
        add("companies", "Company names", "error", f"{len(archived)} archived Hudu companies block names. Unarchive or rename them in Hudu", archived)
    else:
        parts = [f"{len(orgs) - len(existing)} new companies", f"{len(existing)} already in Hudu, matched by name"]
        if renamed:
            parts.append(f"{len(renamed)} repeated names get a number")
        add("companies", "Company names", "ok", ", ".join(parts), [f"Matched: {n}" for n in existing] + [f"Numbered: {n}" for n in renamed])


def _layouts(ctx: Context, add: Any, choices: list[dict[str, Any]]) -> None:
    merged, new = [], 0
    for want in layouts.wanted(ctx):
        target = layouts.choose(ctx, want)
        if target.question:
            row = next(x for x in layouts.load(ctx) if x["name"] == target.candidate)
            current = {field_key(f["label"]): f["field_type"] for f in row.get("fields") or [] if f.get("label")}
            fields = [{"label": label, "incoming": kind, "existing": current.get(field_key(label))} for label, kind in want.fields]
            choices.append({"key": want.key, "name": want.name, "reason": target.question, "candidate": target.candidate, "fields": fields,
                            "common": sum(1 for f in fields if f["existing"]), "only_in_hudu": [f["label"] for f in row.get("fields") or [] if f.get("label") and field_key(f["label"]) not in {field_key(x) for x, _ in want.fields}]})
        elif target.existing:
            merged.append(target.name)
        else:
            new += 1
    if choices:
        add("layouts", "Asset layouts", "choice", f"{len(choices)} layouts look like ones already in Hudu. Choose for each whether to combine them", [f"{c['name']} ~ {c['candidate']}" for c in choices])
    else:
        add("layouts", "Asset layouts", "ok", f"{new} new layouts, {len(merged)} existing ones get missing fields added", merged)


def _size(ctx: Context, add: Any) -> None:
    counts: dict[str, int] = {}
    if not ctx.options.organization_ids:
        for option, resource in COUNTED.items():
            if getattr(ctx.options, option):
                counts[resource] = ctx.itglue.count(resource) or 0
        if ctx.options.flexible_assets:
            for t in ctx.store.raw("flexible_asset_types"):
                if not layouts.skipped_type(ctx, t["attributes"]["name"]):
                    counts["flexible assets"] = counts.get("flexible assets", 0) + (ctx.itglue.count("flexible_assets", **{"filter[flexible-asset-type-id]": t["id"]}) or 0)
    if not counts:
        add("size", "Amount of data", "ok", f"{ctx.store.raw_count('organizations')} organizations selected")
        return
    related = sum(v for k, v in counts.items() if k != "domains") if ctx.options.relations else 0
    minutes = math.ceil(related / 2800) * 5
    text = ", ".join(f"{v:,} {k}" for k, v in counts.items())
    add("size", "Amount of data", "ok", text + (f". IT Glue's call limit makes related items take at least {minutes} minutes" if minutes > 5 else ""))
