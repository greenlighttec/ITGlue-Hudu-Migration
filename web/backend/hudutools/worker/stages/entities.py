"""Companies, websites, locations, contacts, configurations and flexible assets."""
from __future__ import annotations

import html
import re
import threading
from collections.abc import Callable
from typing import Any

from .. import layouts
from ..content import Links
from ..engine import Context, ItemProblem, Stage
from ..export import open_export
from ..hudu import field_key, path_of, unwrap
from ..store import Item
from ..text import clean, day, kind_of, norm, table, unique_names


def itglue_url(row: dict[str, Any]) -> str | None:
    return row["attributes"].get("resource-url")


def company_name(row: dict[str, Any]) -> str | None:
    return clean(row["attributes"].get("organization-name")) or None


def company_id(ctx: Context, row: dict[str, Any]) -> int:
    company = ctx.store.item("organizations", row["attributes"].get("organization-id"))
    if not company:
        raise ItemProblem("Its organization was not migrated", "Fix the company first, then start again", kind="no company")
    return company.hudu_id


def links_of(ctx: Context) -> Links:
    """Built once everything that can be linked to exists."""
    return ctx.once("links", lambda: Links(ctx.store, ctx.shared["hudu_url"], ctx.options.itglue_domains))


# ---------- companies ----------
def hudu_companies(ctx: Context) -> list[dict[str, Any]]:
    return ctx.once("companies", lambda: list(ctx.hudu.list_all("companies").values()))


def company_notes(a: dict[str, Any], extra: dict[str, str] | None = None) -> str:
    extra = extra or {}
    alert = a.get("alert") or extra.get("alert") or ""
    notes = a.get("quick-notes") or extra.get("quick_notes") or ""
    return (f"<div class='callout callout-warning'>{html.escape(alert)}</div>" if alert.strip() else "") + notes


def companies(ctx: Context, stage: Stage) -> None:
    orgs = ctx.store.raw("organizations")
    names = unique_names([(o["id"], o["attributes"]["name"]) for o in orgs])
    known = {c["id"]: c for c in hudu_companies(ctx)}
    by_name = {norm(c["name"]): c for c in known.values()}
    claimed: set[int] = {i.hudu_id for i in ctx.store.items("organizations")}
    lock = threading.Lock()

    def work(org: dict[str, Any]) -> str:
        a, name = org["attributes"], names[org["id"]]
        previous = ctx.store.item("organizations", org["id"])
        if previous and previous.hudu_id in known:
            return "matched"
        if previous:
            ctx.store.drop("organizations", org["id"])
        found = by_name.get(norm(name))
        if found:
            if found.get("archived"):
                raise ItemProblem("An archived Hudu company has this name, so Hudu does not allow a new one", "Unarchive or rename it in Hudu, then start again", kind="archived company")
            with lock:
                if found["id"] in claimed:
                    raise ItemProblem("Two IT Glue organizations match the same Hudu company", "Rename one of them", kind="ambiguous company")
                claimed.add(found["id"])
            ctx.store.put("organizations", org["id"], "Company", found["id"], found["name"], url=path_of(found.get("url")), origin="matched")
            return "matched"
        values = {"name": name, "nickname": a.get("short-name"), "company_type": a.get("organization-type-name"), "notes": company_notes(a), **_address(ctx, org["id"])}
        new = ctx.hudu.create("companies", "company", {k: v for k, v in values.items() if v})
        ctx.store.put("organizations", org["id"], "Company", new["id"], name, url=path_of(new.get("url")))
        return "created"
    ctx.each(stage, ctx.write_pool, orgs, work, name=lambda o: o["attributes"]["name"], url=itglue_url)


def _address(ctx: Context, org_id: str) -> dict[str, Any]:
    index = ctx.once("primary_locations", lambda: _primary(ctx))
    rows = index.get(org_id, [])
    if len(rows) != 1:
        return {}
    a = rows[0]
    return {"address_line_1": a.get("address-1"), "address_line_2": a.get("address-2"), "city": a.get("city"), "state": a.get("region-name"), "zip": a.get("postal-code"),
            "country_name": a.get("country-name"), "phone_number": a.get("phone"), "fax_number": a.get("fax")}


def _primary(ctx: Context) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = {}
    for row in ctx.store.raw("locations"):
        if row["attributes"].get("primary"):
            index.setdefault(str(row["attributes"]["organization-id"]), []).append(row["attributes"])
    return index


# ---------- websites ----------
def websites(ctx: Context, stage: Stage) -> None:
    known = ctx.hudu.list_all("websites")
    index = {(w.get("company_id"), _domain(w["name"])): w for w in known.values()}
    on = ctx.options.website_monitoring

    def work(row: dict[str, Any]) -> str:
        a = row["attributes"]
        previous = ctx.store.item("domains", row["id"])
        if previous and (previous.hudu_id in known or ctx.hudu.exists("websites", previous.hudu_id)):
            return "matched"
        company = company_id(ctx, row)
        found = index.get((company, _domain(a["name"])))
        if found:
            ctx.store.put("domains", row["id"], "Website", found["id"], found["name"], company_id=company, url=path_of(found.get("url")), origin="matched")
            return "matched"
        new = unwrap(ctx.hudu.request("POST", "/websites", json={"website": {
            "name": f"https://{_domain(a['name'])}", "company_id": company, "notes": a.get("notes") or "", "paused": not on, "disable_dns": not on, "disable_ssl": not on, "disable_whois": not on,
            "enable_dmarc_tracking": on, "enable_dkim_tracking": on, "enable_spf_tracking": on}}), "website")
        ctx.store.put("domains", row["id"], "Website", new["id"], a["name"], company_id=company, url=path_of(new.get("url")))
        return "created"
    # Two rows for the same domain of one company become one website.
    rows, seen = [], set()
    for row in ctx.store.raw("domains"):
        key = (row["attributes"].get("organization-id"), _domain(row["attributes"]["name"]))
        if key not in seen:
            seen.add(key)
            rows.append(row)
    ctx.each(stage, ctx.write_pool, rows, work, name=lambda r: r["attributes"]["name"], company=company_name, url=itglue_url)


def _domain(name: str) -> str:
    return re.sub(r"^https?://", "", name.strip().lower()).strip("/")


# ---------- assets of any layout ----------
class Existing:
    """Assets already in one Hudu layout, matched by saved id, ITGlue ID field, id in the ITGlue URL field, then a single unclaimed name in the company."""

    def __init__(self, ctx: Context, kind: str, layout_id: int) -> None:
        self.ctx, self.kind = ctx, kind
        self.assets = ctx.hudu.list_all("assets", asset_layout_id=layout_id)
        self.by_itg: dict[str, dict[str, Any]] = {}
        self.by_name: dict[tuple[int, str], list[dict[str, Any]]] = {}
        for a in self.assets.values():
            values = {field_key(f["label"]): f.get("value") for f in a.get("fields") or [] if f.get("label")}
            itg = str(values.get("itglue_id") or "").strip()
            if not itg and (m := re.search(r"(\d+)/?$", str(values.get("itglue_url") or ""))):
                itg = m[1]
            if itg:
                self.by_itg[itg] = a
            else:
                self.by_name.setdefault((a["company_id"], norm(a["name"])), []).append(a)
        self.claimed = {i.hudu_id for i in ctx.store.items(kind)}
        self.lock = threading.Lock()

    def find(self, itg_id: str, company: int, name: str) -> tuple[dict[str, Any] | None, str]:
        previous = self.ctx.store.item(self.kind, itg_id)
        if previous:
            if previous.hudu_id in self.assets:
                return self.assets[previous.hudu_id], previous.origin
            self.ctx.store.drop(self.kind, itg_id)
        with self.lock:
            if found := self.by_itg.get(itg_id):
                self.claimed.add(found["id"])
                return found, "matched"
            rows = [a for a in self.by_name.get((company, norm(name)), []) if a["id"] not in self.claimed]
            if len(rows) > 1:
                raise ItemProblem(f"{len(rows)} Hudu assets in this company have the same name", "Rename or remove the extra ones in Hudu, then start again", kind="ambiguous match")
            if rows:
                self.claimed.add(rows[0]["id"])
                return rows[0], "matched"
        return None, "created"


def identity(row: dict[str, Any]) -> dict[str, Any]:
    from datetime import date
    a = row["attributes"]
    values = {"Imported from ITGlue": date.today().strftime("%m/%d/%Y"), "ITGlue URL": a.get("resource-url"), "ITGlue ID": str(row["id"]),
              "ITG Date Created": day(a.get("created-at")), "ITG Date Last Updated": day(a.get("updated-at"))}
    return {k: v for k, v in values.items() if v}


def tag_value(items: list[Item]) -> str | None:
    import json
    return json.dumps([{"id": i.hudu_id, "name": i.name} for i in items]) if items else None


def save_asset(ctx: Context, stage: Stage, kind: str, row: dict[str, Any], name: str, layout: dict[str, Any], existing: Existing, values: dict[str, Any] | None) -> str:
    """Creates or fills one asset. values=None only makes sure the asset exists."""
    company = company_id(ctx, row)
    asset, origin = existing.find(str(row["id"]), company, name)
    task = f"fields:{kind}"
    if asset and (values is None or ctx.store.is_done(task, row["id"])):
        ctx.store.put(kind, row["id"], "Asset", asset["id"], asset["name"], company_id=asset["company_id"], url=path_of(asset.get("url")), origin=origin, layout_id=asset["asset_layout_id"])
        return "matched"
    fields = {**identity(row), **(values or {})}
    if asset:
        asset = ctx.hudu.update_asset(asset, fields)
        result = "updated"
    else:
        asset = ctx.hudu.create_asset(company, layout["id"], name, fields)
        result = "created"
    ctx.store.put(kind, row["id"], "Asset", asset["id"], name, company_id=company, url=path_of(asset.get("url")), origin=origin, layout_id=layout["id"])
    if values is not None:
        ctx.store.mark_done(task, row["id"])
    return result


def core_layouts(ctx: Context, stage: Stage) -> None:
    made: dict[str, dict[str, Any]] = ctx.once("core_layouts", dict)

    def specs(key: str, location_layout: int | None) -> list[dict[str, Any]]:
        result = []
        for n, (label, kind, listed) in enumerate(layouts.CORE[key][1], 1):
            spec: dict[str, Any] = {"label": label, "field_type": kind, "show_in_list": listed, "position": n}
            if kind == "AssetTag":
                if not location_layout:
                    continue
                spec["linkable_id"] = location_layout
            result.append(spec)
        return result

    wants = {w.key: w for w in layouts.wanted(ctx) if w.key in layouts.CORE}
    if ctx.options.configurations and ctx.options.split_configurations:
        for name in sorted({configuration_type(c) for c in ctx.store.raw("configurations")}):
            wants[f"configuration-type:{name}"] = layouts.configuration_wanted(ctx, name)
    stage.count("total", len(wants))
    for key, want in wants.items():  # locations first: the others link to it
        core = "configurations" if key.startswith("configuration-type:") else key
        location = made.get("locations")
        layout, result = ctx.write_pool.submit(f"Layout {want.name}", lambda want=want, core=core, location=location: layouts.ensure(ctx, want, specs(core, location and location["id"]))).result()
        made[key] = layout
        stage.count(result)
        stage.count("done")


def configuration_type(row: dict[str, Any]) -> str:
    return clean(row["attributes"].get("configuration-type-name")) or "Configurations"


def _location_tag(ctx: Context, a: dict[str, Any]) -> str | None:
    item = ctx.store.item("locations", a.get("location-id")) if a.get("location-id") else None
    return tag_value([item]) if item else None


def _present(values: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in values.items() if v not in (None, "")}


def location_values(ctx: Context, a: dict[str, Any]) -> dict[str, Any]:
    return {"Address 1": a.get("address-1"), "Address 2": a.get("address-2"), "City": a.get("city"), "Postal Code": a.get("postal-code"), "Region": a.get("region-name"),
            "Country": a.get("country-name"), "Phone": a.get("phone"), "Fax": a.get("fax"), "Notes": a.get("notes")}


def contact_values(ctx: Context, a: dict[str, Any]) -> dict[str, Any]:
    return {"First Name": a.get("first-name"), "Last Name": a.get("last-name"), "Title": a.get("title"), "Contact Type": a.get("contact-type-name"), "Location": _location_tag(ctx, a),
            "Important": "Yes" if a.get("important") else None, "Notes": a.get("notes"), "Emails": table(a.get("contact-emails"), ("label-name", "value", "primary")),
            "Phones": table(a.get("contact-phones"), ("label-name", "value", "extension", "primary"))}


def configuration_values(ctx: Context, a: dict[str, Any]) -> dict[str, Any]:
    return {"Hostname": a.get("hostname"), "Primary IP": a.get("primary-ip"), "MAC Address": a.get("mac-address"), "Default Gateway": a.get("default-gateway"), "Serial Number": a.get("serial-number"),
            "Asset Tag": a.get("asset-tag"), "Position": a.get("position"), "Installed By": a.get("installed-by"), "Purchased By": a.get("purchased-by"), "Notes": a.get("notes"),
            "Operating System Notes": a.get("operating-system-notes"), "Warranty Expires At": day(a.get("warranty-expires-at")), "Installed At": day(a.get("installed-at")),
            "Purchased At": day(a.get("purchased-at")), "Configuration Type Name": a.get("configuration-type-name"), "Configuration Type Kind": a.get("configuration-type-kind"),
            "Configuration Status Name": a.get("configuration-status-name"), "Manufacturer Name": a.get("manufacturer-name"), "Model ID": a.get("model-id") and str(a["model-id"]),
            "Operating System Name": a.get("operating-system-name"), "Location": _location_tag(ctx, a), "Model Name": a.get("model-name"), "Contact Name": a.get("contact-name")}


VALUES: dict[str, Callable[[Context, dict[str, Any]], dict[str, Any]]] = {"locations": location_values, "contacts": contact_values, "configurations": configuration_values}


def display_name(row: dict[str, Any]) -> str:
    a = row["attributes"]
    return clean(a.get("name") or f"{a.get('first-name') or ''} {a.get('last-name') or ''}") or f"IT Glue {row['id']}"


def core_assets(kind: str) -> Callable[[Context, Stage], None]:
    def work(ctx: Context, stage: Stage) -> None:
        made = ctx.once("core_layouts", dict)
        rows: dict[str, list[dict[str, Any]]] = {}
        for row in ctx.store.raw(kind):
            rows.setdefault(f"configuration-type:{configuration_type(row)}" if kind == "configurations" and ctx.options.split_configurations else kind, []).append(row)
        for key, group in rows.items():
            layout = made[key]
            existing = Existing(ctx, kind, layout["id"])

            def one(row: dict[str, Any], layout: dict[str, Any] = layout, existing: Existing = existing) -> str:
                values = {}
                for label, value in _present(VALUES[kind](ctx, row["attributes"])).items():
                    fitted = fit(ctx, layout, label, value)
                    if fitted is not None:
                        values[label] = fitted
                return save_asset(ctx, stage, kind, row, display_name(row), layout, existing, values)
            ctx.each(stage, ctx.write_pool, group, one, name=display_name, company=company_name, url=itglue_url)
    return work


def fit(ctx: Context, layout: dict[str, Any], label: str, value: Any) -> Any:
    """Adapts a value to the type the field really has in Hudu (merged layouts can differ). None = the field cannot take it."""
    live = next((f for f in layout["fields"] if f.get("label") and field_key(f["label"]) == field_key(label)), None)
    if not live:
        return None
    kind = live["field_type"].replace(" ", "")
    is_tag = isinstance(value, str) and value.startswith('[{"id":')
    if kind == "AssetTag":
        return value if is_tag else None
    if is_tag:
        import json
        return ", ".join(x["name"] for x in json.loads(value))
    if kind == "Date":
        return day(value)
    if kind == "Number":
        match = re.fullmatch(r"\s*(-?[\d,]*\.?\d+)\s*%?\s*", str(value))
        return match[1].replace(",", "") if match else None
    if kind == "CheckBox":
        return "true" if str(value).strip().lower() in ("true", "yes", "1") else "false"
    if kind == "ListSelect" and live.get("list_id"):
        return layouts.list_values(ctx, live["list_id"], [str(value)]).get(norm(value))
    return value if isinstance(value, str) else str(value)


# ---------- flexible assets ----------
def _types(ctx: Context) -> list[tuple[dict[str, Any], layouts.Wanted]]:
    wants = {w.key: w for w in layouts.wanted(ctx)}
    used = ctx.once("used_types", lambda: {str(a["attributes"]["flexible-asset-type-id"]) for a in ctx.store.raw("flexible_assets")})
    return [(t, wants[f"flexible:{t['id']}"]) for t in ctx.store.raw("flexible_asset_types") if f"flexible:{t['id']}" in wants and t["id"] in used]


def flexible_layouts(ctx: Context, stage: Stage) -> None:
    """Creates every layout first and adds the fields that link to other layouts afterwards, so links between layouts always resolve."""
    made: dict[str, dict[str, Any]] = ctx.once("flexible_layouts", dict)
    assets: dict[str, list[dict[str, Any]]] = {}
    for a in ctx.store.raw("flexible_assets"):
        assets.setdefault(str(a["attributes"]["flexible-asset-type-id"]), []).append(a["attributes"].get("traits") or {})

    def specs(t: dict[str, Any], want: layouts.Wanted, links: bool) -> list[dict[str, Any]]:
        result = []
        traits = assets.get(t["id"], [])
        for a in layouts.type_fields(ctx, t["id"]):
            kind = layouts.field_type(a)
            if not kind or (kind == "AssetTag") != links:
                continue
            spec: dict[str, Any] = {"label": a["name"], "field_type": kind, "show_in_list": bool(a.get("show-in-list")), "position": a.get("order") or 1, "hint": a.get("hint") or ""}
            if kind == "Date" and a.get("expiration"):
                spec["expiration"] = True
            if kind == "ListSelect":
                options = [o for o in re.split(r"[\r\n]+", str(a.get("default-value") or "")) if o.strip()]
                spec["list_id"] = layouts.ensure_list(ctx, f"{want.name}-{a['name']}", [*options, *(str(x[a["name-key"]]) for x in traits if x.get(a["name-key"]))])
            if kind == "AssetTag":
                other = kind_of(a.get("tag-type"))
                number = re.search(r"(\d+)", str(a.get("tag-type")))
                linked = made.get(number[1]) if other == "flexible_assets" and number else ctx.once("core_layouts", dict).get(other)
                if not linked:
                    continue  # its values become related items
                spec["linkable_id"] = linked["id"]
            result.append(spec)
        return result

    pairs = _types(ctx)

    def first(pair: tuple[dict[str, Any], layouts.Wanted]) -> str:
        t, want = pair
        layout, result = layouts.ensure(ctx, want, specs(t, want, False))
        made[t["id"]] = layout
        return result

    def second(pair: tuple[dict[str, Any], layouts.Wanted]) -> None:
        t, want = pair
        if t["id"] in made and (links := specs(t, want, True)):
            made[t["id"]], _ = layouts.add_fields(ctx, made[t["id"]]["id"], links)
    options: dict[str, Any] = {"name": lambda p: p[1].name, "key": lambda p: p[0]["id"]}
    ctx.each(stage, ctx.write_pool, pairs, first, **options)
    ctx.each(stage, ctx.write_pool, pairs, second, **options)


def _by_type(ctx: Context) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for a in ctx.store.raw("flexible_assets"):
        groups.setdefault(str(a["attributes"]["flexible-asset-type-id"]), []).append(a)
    return groups


def asset_stubs(ctx: Context, stage: Stage) -> None:
    """Every asset gets its Hudu id before any field, password or file refers to it."""
    made = ctx.once("flexible_layouts", dict)
    for type_id, rows in _by_type(ctx).items():
        layout = made.get(type_id)
        if not layout:
            ctx.issue(stage.name, "layout missing", f"{len(rows)} assets were not migrated because their layout could not be prepared", key=f"type-{type_id}", action="Fix the layout issue, then start again")
            stage.count("failed", len(rows))
            continue
        existing = ctx.once(f"existing:{type_id}", lambda layout=layout: Existing(ctx, "flexible_assets", layout["id"]))
        ctx.each(stage, ctx.write_pool, rows, lambda row, layout=layout, existing=existing: save_asset(ctx, stage, "flexible_assets", row, display_name(row), layout, existing, None),
                 name=display_name, company=company_name, url=itglue_url)


def asset_fields(ctx: Context, stage: Stage) -> None:
    from .passwords import password_value
    made = ctx.once("flexible_layouts", dict)
    links = links_of(ctx)

    def one(row: dict[str, Any]) -> str:
        item = ctx.store.item("flexible_assets", row["id"])
        if not item:
            raise ItemProblem("The asset does not exist in Hudu yet", "See its other issue", kind="no asset")
        if ctx.store.is_done("fields:flexible_assets", row["id"]):
            return "matched"
        a = row["attributes"]
        layout = layouts.by_id(ctx, item.extra["layout_id"])
        fields = {f["name-key"]: f for f in layouts.type_fields(ctx, a["flexible-asset-type-id"])}
        values, problems = identity(row), []
        for key, raw in (a.get("traits") or {}).items():
            f = fields.get(key)
            if not f or raw in (None, "", [], {}):
                continue
            label, kind = f["name"], f["kind"]
            value: Any = raw
            if kind in ("Upload", "Header"):
                continue
            if kind == "Tag":
                other, ids = kind_of(f.get("tag-type")), _ids(raw)
                if not other or not ids:
                    continue
                items = [i for i in (ctx.store.item(other, x) for x in ids) if i]
                on_layout = any(x.get("label") and field_key(x["label"]) == field_key(label) for x in layout["fields"])
                if layouts.field_type(f) != "AssetTag" or not on_layout:
                    ctx.store.link("Asset", item.hudu_id, other, ids)
                    continue
                if len(items) < len(ids):
                    problems.append(f"{label}: {len(ids) - len(items)} linked items were not migrated")
                value = tag_value(items)
                if not value:
                    continue
            elif kind == "Password":
                ids = _ids(raw)
                live = next((x for x in layout["fields"] if x.get("label") and field_key(x["label"]) == field_key(label)), None)
                if not live or live["field_type"] != "Password":
                    problems.append(f"{label}: the Hudu field is not a password field, so the password was not written")
                    continue
                found = [(i, v) for i in ids if (v := password_value(ctx, i)[0])]
                if not found:
                    problems.append(f"{label}: IT Glue gave no value for this password")
                    continue
                if len(found) > 1:
                    problems.append(f"{label}: holds {len(found)} passwords, only the first was written")
                value = found[0][1]
                ctx.store.put("passwords", found[0][0], "Asset", item.hudu_id, item.name, company_id=item.company_id, url=item.url, origin="embedded")
            elif kind == "Textbox":
                value, missing = links.rewrite_html(str(raw))
                problems += [f"{label}: link not found in Hudu: {m}" for m in missing]
            elif kind == "Text":
                value, missing = links.rewrite_text(str(raw))
                problems += [f"{label}: link not found in Hudu: {m}" for m in missing]
            fitted = fit(ctx, layout, label, value)
            if fitted is None:
                problems.append(f"{label}: the Hudu field cannot hold this value")
            else:
                values[label] = fitted
        asset = ctx.hudu.request("GET", f"/companies/{item.company_id}/assets/{item.hudu_id}")
        ctx.hudu.update_asset(unwrap(asset, "asset"), values)
        ctx.store.mark_done("fields:flexible_assets", row["id"])
        if problems:
            ctx.issue(stage.name, "partly migrated", "; ".join(problems), key=f"partly-{row['id']}", item=display_name(row), company=company_name(row), severity="warning",
                      action="Complete these fields in Hudu", itglue_url=itglue_url(row), hudu_url=ctx.shared["hudu_url"] + (item.url or ""))
        return "updated"
    groups = {t: group for t, group in _by_type(ctx).items() if t in made}
    ctx.each(stage, ctx.write_pool, [r for group in groups.values() for r in group], one, name=display_name, company=company_name, url=itglue_url)

    def require(type_id: str) -> None:
        """Hudu refuses assets that lack a required field, so fields only become required now, and only when every asset has a value."""
        item = ctx.store.item("layouts", f"flexible:{type_id}")
        if not item or item.origin != "created" or not all(ctx.store.is_done("fields:flexible_assets", r["id"]) for r in groups[type_id]):
            return
        needed = {field_key(f["name"]) for f in layouts.type_fields(ctx, type_id) if f.get("required") and layouts.field_type(f)
                  and all((r["attributes"].get("traits") or {}).get(f["name-key"]) not in (None, "", [], {}) for r in groups[type_id])}
        layout = layouts.refresh(ctx, item.hudu_id)
        if any(field_key(f["label"]) in needed and not f.get("required") for f in layout["fields"] if f.get("label")):
            fields = [{**f, "required": True} if f.get("label") and field_key(f["label"]) in needed else f for f in layout["fields"]]
            ctx.hudu.update("asset_layouts", "asset_layout", layout["id"], {**layout, "fields": fields})
    ctx.each(stage, ctx.write_pool, groups, require, name=lambda t: f"required fields of {ctx.shared['flexible_layouts']['value'][t]['name']}", key=lambda t: f"required-{t}")


def _ids(raw: Any) -> list[str]:
    values = raw.get("values", raw) if isinstance(raw, dict) else raw
    result = []
    for v in values if isinstance(values, list) else [values]:
        id_ = (v.get("id") or v.get("resource-id")) if isinstance(v, dict) else v
        if id_ and str(id_).isdigit():
            result.append(str(id_))
    return result


# ---------- links inside notes that were written before their targets existed ----------
def notes(ctx: Context, stage: Stage) -> None:
    links = links_of(ctx)
    extra = {r.get("id") or norm(r.get("name")): r for r in open_export(ctx).rows("organizations.csv")} if ctx.store.get("export_ready") else {}

    def company(org: dict[str, Any]) -> str:
        item = ctx.store.item("organizations", org["id"])
        if not item or item.origin != "created" or ctx.store.is_done("notes:organizations", org["id"]):
            return "skipped"
        text = company_notes(org["attributes"], extra.get(org["id"]) or extra.get(norm(org["attributes"]["name"])))
        new, _ = links.rewrite_html(text)
        if new and new != company_notes(org["attributes"]):
            ctx.hudu.update("companies", "company", item.hudu_id, {"name": item.name, "notes": new})
        ctx.store.mark_done("notes:organizations", org["id"])
        return "updated" if new else "skipped"

    def asset(pair: tuple[str, dict[str, Any]]) -> str:
        kind, row = pair
        item = ctx.store.item(kind, row["id"])
        if not item or ctx.store.is_done(f"notes:{kind}", row["id"]):
            return "skipped"
        fields = {}
        for label, key in (("Notes", "notes"), ("Operating System Notes", "operating-system-notes")):
            old = row["attributes"].get(key) or ""
            new, missing = links.rewrite_html(old)
            if missing:
                ctx.issue(stage.name, "links not found", "; ".join(missing), key=f"links-{kind}-{row['id']}", item=item.name, severity="warning", itglue_url=itglue_url(row), action="Correct the links in Hudu")
            if new != old:
                fields[label] = new
        if fields:
            ctx.hudu.update_asset(unwrap(ctx.hudu.request("GET", f"/companies/{item.company_id}/assets/{item.hudu_id}"), "asset"), fields)
        ctx.store.mark_done(f"notes:{kind}", row["id"])
        return "updated" if fields else "skipped"

    ctx.each(stage, ctx.write_pool, ctx.store.raw("organizations"), company, name=lambda o: o["attributes"]["name"])
    linked = [(k, r) for k in VALUES for r in ctx.store.raw(k) if any(mark in f"{r['attributes'].get('notes')}{r['attributes'].get('operating-system-notes')}" for mark in ("itglue", "/DOC-", *ctx.options.itglue_domains))]
    ctx.each(stage, ctx.write_pool, linked, asset, name=lambda p: display_name(p[1]), key=lambda p: f"{p[0]}-{p[1]['id']}")


