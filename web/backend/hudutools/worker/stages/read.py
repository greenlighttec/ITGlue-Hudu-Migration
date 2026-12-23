"""Reading IT Glue. Pages are fetched by all IT Glue threads at once and saved, so a resumed run does not read twice."""
from __future__ import annotations

from typing import Any

from ..engine import Context, Stage
from ..http import ApiError
from ..text import WITHOUT_COUNTERPART, kind_of


def in_scope(ctx: Context, row: dict[str, Any]) -> bool:
    wanted = ctx.once("scope", lambda: {str(i) for i in ctx.options.organization_ids})
    return not wanted or str(row["attributes"].get("organization-id")) in wanted


def read_all(ctx: Context, stage: Stage, kind: str, resource: str, *, scoped: bool = True, add: dict[str, Any] | None = None, **params: Any) -> None:
    mark = f"{resource}?{sorted(params.items())}"
    if ctx.store.is_done(f"read:{kind}", mark):
        return

    def save(number: int) -> int:
        ctx.check_stop()
        rows, pages = ctx.itglue.page(resource, number, params)
        for row in rows:
            row["attributes"].update(add or {})
        keep = [r for r in rows if not scoped or in_scope(ctx, r)]
        ctx.store.put_raw(kind, keep)
        stage.count("total", len(keep))
        stage.count("done", len(keep))
        return pages
    pages = ctx.read_pool.submit(f"Read {kind.replace('_', ' ')}", lambda: save(1)).result()
    for future in [ctx.read_pool.submit(f"Read {kind.replace('_', ' ')}, page {n}", lambda n=n: save(n)) for n in range(2, pages + 1)]:
        future.result()
    ctx.store.mark_done(f"read:{kind}", mark)


def organizations(ctx: Context, stage: Stage) -> None:
    read_all(ctx, stage, "organizations", "organizations", scoped=False)
    if ctx.options.organization_ids:
        wanted = {str(i) for i in ctx.options.organization_ids}
        with ctx.store.lock:
            ctx.store.db.execute(f"delete from raw where kind = 'organizations' and id not in ({','.join('?' * len(wanted))})", tuple(wanted))


def types(ctx: Context, stage: Stage) -> None:
    read_all(ctx, stage, "flexible_asset_types", "flexible_asset_types", scoped=False)
    for t in ctx.store.raw("flexible_asset_types"):
        read_all(ctx, stage, "flexible_asset_fields", f"flexible_asset_types/{t['id']}/relationships/flexible_asset_fields", scoped=False, add={"flexible-asset-type-id": t["id"]})


def simple(kind: str) -> Any:
    def work(ctx: Context, stage: Stage) -> None:
        read_all(ctx, stage, kind, kind)
    return work


def flexible_assets(ctx: Context, stage: Stage) -> None:
    from ..layouts import skipped_type
    for t in ctx.store.raw("flexible_asset_types"):
        if not skipped_type(ctx, t["attributes"]["name"]):
            read_all(ctx, stage, "flexible_assets", "flexible_assets", **{"filter[flexible-asset-type-id]": t["id"]})


# ---------- related items: IT Glue only returns them item by item ----------
RELATED = ("flexible_assets", "configurations", "documents", "passwords", "contacts", "locations")


def related(ctx: Context, stage: Stage) -> None:
    rows = [(kind, i.itg_id, i) for kind in RELATED for i in ctx.store.items(kind) if not ctx.store.is_done(f"related:{kind}", i.itg_id)]

    def fetch(row: tuple[str, str, Any]) -> str:
        kind, itg_id, item = row
        paths = [f"/{kind}/{itg_id}"]
        if kind == "documents" and item.extra.get("organization_id"):
            paths.append(f"/organizations/{item.extra['organization_id']}/relationships/documents/{itg_id}")
        for n, path in enumerate(paths):
            try:
                reply = ctx.itglue.get(path, include="related_items")
                break
            except ApiError as exc:
                if exc.status not in (400, 404) or n == len(paths) - 1:
                    raise
        found = 0
        for other in reply.get("included") or []:
            if "related" not in str(other.get("type", "")).lower():
                continue
            a = other.get("attributes") or {}
            name = a.get("destination-type") or a.get("destination_type") or a.get("asset-type") or a.get("resource-type")
            other_id = a.get("destination-id") or a.get("destination_id") or a.get("resource-id")
            other_kind = kind_of(name)
            if other_kind and other_id:
                ctx.store.link(item.hudu_type, item.hudu_id, other_kind, [other_id])
                found += 1
            elif not other_kind and "".join(c for c in str(name).lower() if c.isalpha()).removesuffix("s") not in WITHOUT_COUNTERPART:
                ctx.issue(stage.name, "unknown related item type", f"IT Glue returned a related item of type {name!r}, which is not migrated", key=f"type-{name}", severity="warning")
        ctx.store.mark_done(f"related:{kind}", itg_id)
        return "matched" if found else "skipped"
    ctx.each(stage, ctx.read_pool, rows, fetch, name=lambda r: r[2].name, key=lambda r: f"{r[0]}-{r[1]}")
