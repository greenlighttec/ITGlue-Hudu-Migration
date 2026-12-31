"""Passwords. Values come from the export; the few it lacks are read one by one."""
from __future__ import annotations

import threading
from typing import Any

from ..engine import Context, ItemProblem, Stage
from ..export import open_export
from ..hudu import path_of
from ..store import Item
from ..text import clean, kind_of, norm, otp_secret
from .entities import company_id, company_name, itglue_url

PLACEHOLDER = "WAS-BLANK-REPLACE-WITH-REAL-PASSWORD"


def _rows(ctx: Context) -> dict[str, dict[str, str]]:
    def load() -> dict[str, dict[str, str]]:
        return {r["id"]: r for r in open_export(ctx).rows("passwords.csv")} if ctx.store.get("export_ready") else {}
    return ctx.once("password_rows", load)


def password_value(ctx: Context, itg_id: str) -> tuple[str, str]:
    """(password, OTP secret); empty strings when IT Glue has none."""
    row = _rows(ctx).get(str(itg_id))
    if row and row.get("password"):
        return row["password"], row.get("otp_secret", "")
    a = ctx.itglue.get(f"/passwords/{itg_id}", show_password="true")["data"]["attributes"]
    return a.get("password") or "", (row or {}).get("otp_secret") or a.get("otp-secret") or ""


ASSETS = ("flexible_assets", "configurations", "contacts", "locations")


def owner_asset(ctx: Context, kind: str | None, itg_id: Any, company: int) -> Item | None:
    """The asset a password belongs to. IT Glue ids are only looked up among items of the kind it names, and only in the password's own
    company. When it names no kind we know, a single match counts and several do not: a wrong owner is worse than none."""
    kinds = ASSETS if kind is None else (kind,) if kind in ASSETS else ()
    found = [i for k in kinds if (i := ctx.store.item(k, itg_id)) and i.company_id == company]
    return found[0] if len(found) == 1 else None


def passwords(ctx: Context, stage: Stage) -> None:
    known = ctx.hudu.list_all("asset_passwords")
    index: dict[tuple[int, str, str], list[dict[str, Any]]] = {}
    for p in known.values():
        index.setdefault((p.get("company_id"), norm(p["name"]), norm(p.get("username"))), []).append(p)
    claimed = {i.hudu_id for i in ctx.store.items("passwords") if i.origin != "embedded"}
    lock = threading.Lock()

    def work(row: dict[str, Any]) -> str:
        a = row["attributes"]
        previous = ctx.store.item("passwords", row["id"])
        if previous and previous.origin != "embedded" and (previous.hudu_id in known or ctx.hudu.exists("asset_passwords", previous.hudu_id)):
            return "matched"
        company = company_id(ctx, row)
        with lock:
            same = [p for p in index.get((company, norm(a["name"]), norm(a.get("username"))), []) if p["id"] not in claimed]
            if len(same) == 1:
                claimed.add(same[0]["id"])
        if len(same) == 1:
            ctx.store.put("passwords", row["id"], "AssetPassword", same[0]["id"], same[0]["name"], company_id=company, url=path_of(same[0].get("url")), origin="matched")
            return "matched"
        if len(same) > 1:
            raise ItemProblem(f"{len(same)} Hudu passwords in this company have the same name and username", "Remove the extra ones in Hudu, then start again", kind="ambiguous match")
        value, otp = password_value(ctx, row["id"])
        if not value.strip():
            if ctx.options.empty_passwords == "skip":
                raise ItemProblem("IT Glue gave no value for this password (it may be vaulted or empty)", "Add the password in Hudu by hand", severity="warning", kind="empty password")
            value = PLACEHOLDER
        values = {"name": clean(a["name"]), "company_id": company, "password": value, "in_portal": False, "username": a.get("username"), "url": a.get("url"), "description": a.get("notes")}
        secret = otp_secret(otp)
        if secret:
            values["otp_secret"] = secret
        parent = a.get("resource-id")
        kind = kind_of(a.get("resource-type"))
        related = kind if kind in ("domains", "documents") else None  # Hudu cannot attach a password to these; they become related items
        owner = owner_asset(ctx, kind, parent, company) if parent and not related else None
        if owner:
            values |= {"passwordable_type": "Asset", "passwordable_id": owner.hudu_id}
        new = ctx.hudu.create("asset_passwords", "asset_password", {k: v for k, v in values.items() if v not in (None, "")})
        ctx.store.put("passwords", row["id"], "AssetPassword", new["id"], values["name"], company_id=company, url=path_of(new.get("url")))
        if parent and related:
            ctx.store.link("AssetPassword", new["id"], related, [parent])
        if parent and not related and not owner:
            ctx.issue(stage.name, "owner missing", "The item this password belongs to was not migrated or is not clear; the password was added to the company", key=f"owner-{row['id']}", item=a["name"],
                      company=company_name(row), severity="warning", itglue_url=itglue_url(row), action="Attach the password to the right asset in Hudu")
        if otp and not secret:
            ctx.issue(stage.name, "OTP not migrated", "The one-time code secret is not in a format Hudu accepts", key=f"otp-{row['id']}", item=a["name"], company=company_name(row), severity="warning",
                      itglue_url=itglue_url(row), action="Set up the one-time code in Hudu by hand")
        return "created"
    # Passwords that live in a flexible asset field are written with that asset.
    rows = [r for r in ctx.store.raw("passwords") if r["attributes"].get("resource-type") != "flexible-asset-traits"]
    ctx.each(stage, ctx.write_pool, rows, work, name=lambda r: r["attributes"]["name"], company=company_name, url=itglue_url)


def descriptions(ctx: Context, stage: Stage) -> None:
    """IT Glue links in password notes, once every target exists."""
    from .entities import links_of
    links = links_of(ctx)

    def work(row: dict[str, Any]) -> str:
        item = ctx.store.item("passwords", row["id"])
        old = row["attributes"].get("notes") or ""
        new, missing = links.rewrite_text(old)
        if missing:
            ctx.issue(stage.name, "links not found", "; ".join(missing), key=f"links-{row['id']}", item=row["attributes"]["name"], company=company_name(row), severity="warning", action="Correct the links in Hudu")
        if not item or item.origin != "created" or new == old or ctx.store.is_done("notes:passwords", row["id"]):
            return "skipped"
        ctx.hudu.update("asset_passwords", "asset_password", item.hudu_id, {"name": item.name, "company_id": item.company_id, "description": new})
        ctx.store.mark_done("notes:passwords", row["id"])
        return "updated"
    rows = [r for r in ctx.store.raw("passwords") if links.in_text.search(r["attributes"].get("notes") or "")]
    ctx.each(stage, ctx.write_pool, rows, work, name=lambda r: r["attributes"]["name"], company=company_name)
