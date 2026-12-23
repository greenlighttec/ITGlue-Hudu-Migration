"""Related items and archiving."""
from __future__ import annotations

import threading
from typing import Any

from ..engine import Context, Stage
from ..export import open_export
from ..http import ApiError
from ..store import Item
from ..text import is_yes

End = tuple[str, int]


def pair(a: End, b: End) -> tuple[End, End]:
    """Hudu shows a relation on both sides and refuses the reverse as a duplicate, so direction is ignored."""
    return (a, b) if a <= b else (b, a)


def relations(ctx: Context, stage: Stage) -> None:
    wanted: dict[tuple[End, End], tuple[End, End]] = {}
    missing = 0
    for from_type, from_id, to_kind, to_id in ctx.store.links():
        item = ctx.store.item(to_kind, to_id)
        if not item:
            missing += 1
            continue
        a, b = (from_type, from_id), (item.hudu_type, item.hudu_id)
        if a != b:
            wanted.setdefault(pair(a, b), (a, b))
    if missing:
        ctx.issue(stage.name, "target missing", f"{missing} related items point to something that was not migrated (outside the selected organizations, deleted, or failed)", key="missing", severity="info")
    if not wanted:
        return
    existing = {pair((r["fromable_type"], r["fromable_id"]), (r["toable_type"], r["toable_id"])) for r in ctx.hudu.list("relations")}
    rows = [ends for key, ends in wanted.items() if key not in existing]
    stage.count("total", len(wanted) - len(rows))
    stage.count("done", len(wanted) - len(rows))
    stage.count("matched", len(wanted) - len(rows))

    def work(ends: tuple[End, End]) -> str:
        (from_type, from_id), (to_type, to_id) = ends
        try:
            ctx.hudu.request("POST", "/relations", json={"relation": {"fromable_type": from_type, "fromable_id": from_id, "toable_type": to_type, "toable_id": to_id}})
            return "created"
        except ApiError as exc:
            if "duplicate" in str(exc).lower():
                return "matched"
            raise
    ctx.each(stage, ctx.write_pool, rows, work, name=lambda e: f"{e[0][0]} {e[0][1]} - {e[1][0]} {e[1][1]}", key=lambda e: f"{e[0][0]}-{e[0][1]}-{e[1][0]}-{e[1][1]}")


def archiving(ctx: Context, stage: Stage) -> None:
    """Archives what was archived in IT Glue. Items that were in Hudu before are never archived."""
    items: list[Item] = []
    for kind in ("configurations", "flexible_assets", "passwords", "contacts", "locations"):
        for row in ctx.store.raw(kind):
            if row["attributes"].get("archived") is True and (item := ctx.store.item(kind, row["id"])):
                items.append(item)
    if ctx.options.documents and ctx.store.get("export_ready"):
        for doc in open_export(ctx).rows("documents.csv"):
            if is_yes(doc.get("archived")) and (item := ctx.store.item("documents", doc["id"])):
                items.append(item)
    lock = threading.Lock()
    kept: list[Any] = []

    def work(item: Item) -> str:
        if item.origin != "created":
            with lock:
                kept.append(item)
            return "skipped"
        if ctx.store.is_done(f"archive:{item.kind}", item.itg_id):
            return "matched"
        ctx.hudu.archive(item.hudu_type, item.hudu_id, item.company_id)
        ctx.store.mark_done(f"archive:{item.kind}", item.itg_id)
        return "updated"
    ctx.each(stage, ctx.write_pool, items, work, name=lambda i: i.name, key=lambda i: f"{i.kind}-{i.itg_id}")
