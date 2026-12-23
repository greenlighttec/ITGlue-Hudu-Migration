"""Hudu asset layouts: choosing the target, adding missing fields, list values. Existing fields are never changed or removed."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from .engine import Context, ItemProblem
from .hudu import field_key, unwrap
from .text import IDENTITY_FIELDS, clean, kind_of, norm, singular

COLOR, ICON_COLOR = "#2f5d8a", "#ffffff"
_lock = threading.RLock()

CORE: dict[str, tuple[str, list[tuple[str, str, bool]]]] = {
    "locations": ("fas fa-building", [("Address 1", "Text", True), ("Address 2", "Text", False), ("City", "Text", True), ("Postal Code", "Text", False), ("Region", "Text", False),
                                      ("Country", "Text", False), ("Phone", "Text", True), ("Fax", "Text", False), ("Notes", "RichText", False)]),
    "configurations": ("fas fa-sitemap", [
        ("Hostname", "Text", True), ("Primary IP", "Text", True), ("MAC Address", "Text", False), ("Default Gateway", "Text", False), ("Serial Number", "Text", False),
        ("Asset Tag", "Text", False), ("Position", "Text", False), ("Installed By", "Text", False), ("Purchased By", "Text", False), ("Notes", "RichText", False),
        ("Operating System Notes", "RichText", False), ("Warranty Expires At", "Date", False), ("Installed At", "Date", False), ("Purchased At", "Date", False),
        ("Configuration Type Name", "Text", True), ("Configuration Type Kind", "Text", False), ("Configuration Status Name", "Text", False), ("Manufacturer Name", "Text", False),
        ("Model ID", "Text", False), ("Operating System Name", "Text", False), ("Location", "AssetTag", False), ("Model Name", "Text", False), ("Contact Name", "Text", False)]),
    "contacts": ("fas fa-users", [("First Name", "Text", False), ("Last Name", "Text", False), ("Title", "Text", True), ("Contact Type", "Text", True), ("Location", "AssetTag", False),
                                  ("Important", "Text", False), ("Notes", "RichText", False), ("Emails", "RichText", False), ("Phones", "RichText", False)]),
}
SIMPLE_KINDS = {"Checkbox": "CheckBox", "Date": "Date", "Header": "Heading", "Number": "Number", "Percent": "Number", "Text": "Text", "Textbox": "RichText", "Password": "Password",
                "Select": "ListSelect"}


@dataclass(frozen=True)
class Wanted:
    """A layout this migration needs. `key` identifies it in options.layout_decisions."""
    key: str
    name: str
    icon: str
    fields: tuple[tuple[str, str], ...]     # label, Hudu type; for comparison only


@dataclass(frozen=True)
class Target:
    name: str
    existing: dict[str, Any] | None
    question: str = ""                      # "same name" or "similar name": the user should choose
    candidate: str = ""


def load(ctx: Context) -> list[dict[str, Any]]:
    return ctx.once("layouts", lambda: list(ctx.hudu.list("asset_layouts", 25)))


def refresh(ctx: Context, layout_id: int) -> dict[str, Any]:
    fresh = ctx.hudu.get("asset_layouts", "asset_layout", layout_id)
    rows = load(ctx)
    with _lock:
        for n, row in enumerate(rows):
            if row["id"] == fresh["id"]:
                rows[n] = fresh
                break
        else:
            rows.append(fresh)
    return fresh


def by_id(ctx: Context, layout_id: int) -> dict[str, Any]:
    return next((x for x in load(ctx) if x["id"] == layout_id), None) or refresh(ctx, layout_id)


def field_type(attributes: dict[str, Any]) -> str | None:
    """Hudu type of an IT Glue field. None = no field: uploads become attachments, other tags become related items."""
    kind = attributes.get("kind") or ""
    if kind == "Tag":
        return "AssetTag" if kind_of(attributes.get("tag-type")) in ("contacts", "configurations", "locations", "flexible_assets") else None
    return SIMPLE_KINDS.get(kind)


def type_fields(ctx: Context, type_id: Any) -> list[dict[str, Any]]:
    index = ctx.once("type_fields", lambda: _index_fields(ctx))
    return index.get(str(type_id), [])


def _index_fields(ctx: Context) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = {}
    for f in ctx.store.raw("flexible_asset_fields"):
        index.setdefault(str(f["attributes"]["flexible-asset-type-id"]), []).append(f["attributes"])
    for rows in index.values():
        rows.sort(key=lambda a: a.get("order") or 0)
    return index


def skipped_type(ctx: Context, name: str) -> bool:
    return ctx.options.skip_integrator_layouts and any(mark in name.lower() for mark in ("(auto)", "(liongard)"))


def wanted(ctx: Context) -> list[Wanted]:
    o, result = ctx.options, []
    core = {"locations": (o.locations, o.locations_layout), "contacts": (o.contacts, o.contacts_layout), "configurations": (o.configurations and not o.split_configurations, o.configurations_layout)}
    for key, (enabled, name) in core.items():
        if enabled:
            result.append(Wanted(key, name, CORE[key][0], tuple((label, kind) for label, kind, _ in CORE[key][1])))
    if o.flexible_assets:
        for t in ctx.store.raw("flexible_asset_types"):
            name = clean(t["attributes"]["name"])
            if not skipped_type(ctx, name):
                fields = tuple((a["name"], kind) for a in type_fields(ctx, t["id"]) if (kind := field_type(a)))
                result.append(Wanted(f"flexible:{t['id']}", o.layout_prefix + name, t["attributes"].get("icon") or "", fields))
    return result


def configuration_wanted(ctx: Context, type_name: str) -> Wanted:
    return Wanted(f"configuration-type:{type_name}", ctx.options.layout_prefix + type_name, CORE["configurations"][0], tuple((label, kind) for label, kind, _ in CORE["configurations"][1]))


def choose(ctx: Context, want: Wanted) -> Target:
    rows = load(ctx)
    named = {norm(x["name"]): x for x in rows}
    ours = ctx.store.item("layouts", want.key)
    if ours and (row := next((x for x in rows if x["id"] == ours.hudu_id), None)):
        return Target(row["name"], row)
    same = named.get(norm(want.name))
    if same and any(field_key(f["label"]) == "itglue_id" for f in same.get("fields") or []):
        return Target(same["name"], same)  # made by an earlier IT Glue migration
    similar = same or next((x for x in rows if singular(x["name"]) == singular(want.name)), None)
    apart = f"{want.name} (IT Glue)" if same else want.name
    decision = ctx.options.layout_decisions.get(want.key)
    if decision and decision.action == "merge":
        name = decision.target or (similar["name"] if similar else want.name)
        row = named.get(norm(name))
        if not row:
            raise ItemProblem(f"The Hudu layout {name!r} chosen for {want.name!r} does not exist", "Choose an existing layout")
        return Target(row["name"], row)
    if decision:
        name = decision.target or apart
        return Target(name, named.get(norm(name)))
    if not similar:
        return Target(want.name, None)
    if ctx.options.on_layout_collision == "merge" and same:
        return Target(same["name"], same)
    if ctx.options.on_layout_collision == "separate":
        return Target(apart, named.get(norm(apart)))
    return Target(want.name, None, "same name" if same else "similar name", similar["name"])


def ensure(ctx: Context, want: Wanted, fields: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """The Hudu layout for `want` with at least these fields. Returns it with created, matched or updated."""
    target = choose(ctx, want)
    fields = [*fields, *IDENTITY_FIELDS]
    if target.existing:
        layout, added = add_fields(ctx, target.existing["id"], fields)
        previous = ctx.store.item("layouts", want.key)
        origin = previous.origin if previous and previous.hudu_id == layout["id"] else "matched"
        ctx.store.put("layouts", want.key, "Layout", layout["id"], layout["name"], origin=origin)
        return layout, "updated" if added else "matched"
    created = ctx.hudu.create("asset_layouts", "asset_layout", {
        "name": target.name, "icon": want.icon or "fas fa-circle", "color": COLOR, "icon_color": ICON_COLOR, "include_passwords": True, "include_photos": True,
        "include_comments": True, "include_files": True, "fields": fields})
    ctx.store.put("layouts", want.key, "Layout", created["id"], target.name)
    layout = refresh(ctx, created["id"])
    if not layout.get("active"):
        ctx.hudu.update("asset_layouts", "asset_layout", layout["id"], {**layout, "active": True})
        layout = refresh(ctx, layout["id"])
    return layout, "created"


def add_fields(ctx: Context, layout_id: int, specs: list[dict[str, Any]]) -> tuple[dict[str, Any], int]:
    with _lock:
        layout = refresh(ctx, layout_id)
        current = [f for f in layout.get("fields") or [] if f.get("label")]
        keys = {field_key(f["label"]) for f in current}
        used = {int(f.get("position") or 0) for f in current}
        new = []
        for spec in specs:
            key = field_key(spec["label"])
            if key in keys:
                continue
            keys.add(key)
            position = spec.get("position")
            if position is None or position in used:
                position = max(used, default=0) + 1
            used.add(position)
            new.append({**spec, "position": position, "required": False})
        if not new:
            return layout, 0
        ctx.hudu.update("asset_layouts", "asset_layout", layout_id, {**layout, "fields": [*({k: v for k, v in f.items() if v not in (None, "")} for f in current), *new]})
        layout = refresh(ctx, layout_id)
        live = {field_key(f["label"]) for f in layout["fields"]}
        lost = [f["label"] for f in new if field_key(f["label"]) not in live]
        if lost:
            raise ItemProblem(f"Hudu did not add these fields to the layout {layout['name']!r}: {', '.join(lost)}", "Add them in Hudu under Admin > Asset Layouts, then start again")
        return layout, len(new)


def ensure_list(ctx: Context, name: str, values: list[str]) -> int:
    """Hudu list with at least these values; returns its id."""
    with _lock:
        lists = ctx.once("lists", lambda: {norm(x["name"]): x for x in ctx.hudu.list("lists")})
        found = lists.get(norm(name))
        values = list({norm(v): clean(v) for v in values if clean(v)}.values())
        if not found:
            created = unwrap(ctx.hudu.request("POST", "/lists", json={"list": {"name": name, "list_items_attributes": [{"name": v} for v in values]}}), "list")
            lists[norm(name)] = {**created, "name": name}
            ctx.once("list_values", dict)[created["id"]] = {norm(v): v for v in values}
            return created["id"]
        list_values(ctx, found["id"], values)
        return found["id"]


def list_values(ctx: Context, list_id: int, needed: list[str]) -> dict[str, str]:
    """{normalized value: spelling in Hudu}; adds the ones that are missing."""
    with _lock:
        cache = ctx.once("list_values", dict)
        if list_id not in cache:
            row = unwrap(ctx.hudu.request("GET", f"/lists/{list_id}"), "list")
            cache[list_id] = {norm(i["name"]): i["name"] for i in row.get("list_items") or []}
        missing = [clean(v) for v in needed if clean(v) and norm(v) not in cache[list_id]]
        if missing:
            row = unwrap(ctx.hudu.request("GET", f"/lists/{list_id}"), "list")
            ctx.hudu.request("PUT", f"/lists/{list_id}", json={"list": {"name": row["name"], "list_items_attributes": [{"name": v} for v in missing]}})
            row = unwrap(ctx.hudu.request("GET", f"/lists/{list_id}"), "list")
            cache[list_id] = {norm(i["name"]): i["name"] for i in row.get("list_items") or []}
        return cache[list_id]
