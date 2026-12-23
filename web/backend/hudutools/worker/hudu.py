"""Hudu client. Request shapes follow Hudu's HuduAPI PowerShell module."""
from __future__ import annotations

import mimetypes
import re
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .http import ApiError, Client, Gate

if TYPE_CHECKING:
    from .export import Entry

RELATION_TYPES = {"Asset", "Website", "Procedure", "AssetPassword", "Company", "Article"}


def field_key(label: str) -> str:
    """Hudu addresses custom fields by lower-case label with underscores."""
    return re.sub(r"[\s_]+", "_", label.strip().lower())


def path_of(url: str | None) -> str | None:
    """Host-free form: Hudu builds URLs from its configured domain, which can differ from the one people use."""
    if not url:
        return None
    parts = urlsplit(url)
    return parts.path + (f"?{parts.query}" if parts.query else "")


def unwrap(reply: Any, name: str) -> dict[str, Any]:
    row = reply.get(name, reply) if isinstance(reply, dict) else None
    if not isinstance(row, dict) or not row.get("id"):
        raise ApiError(200, f"Hudu answered without a {name}")
    return row


class Hudu(Client):
    calls_field = "hudu_calls"

    def __init__(self, base: str, key: str, **kwargs: Any) -> None:
        super().__init__(f"{base}/api/v1", {"x-api-key": key, "Accept": "application/json"}, Gate(100_000, 300), **kwargs)  # Hudu's own 429 sets the pace

    def version(self) -> str:
        return str(self.request("GET", "/api_info").get("version", "unknown"))

    def password_access_problem(self) -> str | None:
        try:
            self.request("GET", "/asset_passwords", params={"page": 1, "page_size": 1})
            return None
        except ApiError as exc:
            if exc.status in (401, 403):
                return "The Hudu API key has no password access. Turn it on under Admin > API Keys"
            raise

    def list(self, resource: str, page_size: int = 250, **params: Any) -> Iterator[dict[str, Any]]:
        """All rows. Goes on until a page brings nothing new, so a smaller server-side page size cannot cut the list short."""
        seen: set[int] = set()
        page = 1
        while True:
            reply = self.request("GET", f"/{resource}", params={**params, "page": page, "page_size": page_size})
            rows = reply.get(resource, []) if isinstance(reply, dict) else reply or []
            fresh = [r for r in rows if r["id"] not in seen]
            if not fresh:
                return
            seen.update(r["id"] for r in fresh)
            yield from fresh
            page += 1

    def list_all(self, resource: str, page_size: int = 250, **params: Any) -> dict[int, dict[str, Any]]:
        """All rows by id, archived ones included. Without those, a repeated run would create archived items a second time."""
        rows = {r["id"]: r for r in self.list(resource, page_size, **params)}
        for r in self.list(resource, page_size, **params, archived="true"):
            rows.setdefault(r["id"], {**r, "archived": True})
        return rows

    def exists(self, resource: str, id: int) -> bool:
        try:
            self.request("GET", f"/{resource}/{int(id)}")
            return True
        except ApiError as exc:
            if exc.status == 404:
                return False
            raise

    def get(self, resource: str, name: str, id: int) -> dict[str, Any]:
        return unwrap(self.request("GET", f"/{resource}/{int(id)}"), name)

    def create(self, resource: str, name: str, values: dict[str, Any]) -> dict[str, Any]:
        return unwrap(self.request("POST", f"/{resource}", json={name: values}), name)

    def update(self, resource: str, name: str, id: int, values: dict[str, Any]) -> dict[str, Any]:
        if not id:
            raise ValueError(f"refusing to update a {name} without an id")
        return unwrap(self.request("PUT", f"/{resource}/{int(id)}", json={name: values}), name)

    # ---------- assets ----------
    def create_asset(self, company_id: int, layout_id: int, name: str, fields: dict[str, Any]) -> dict[str, Any]:
        return unwrap(self.request("POST", f"/companies/{int(company_id)}/assets",
                                   json={"asset": {"name": name, "asset_layout_id": layout_id, "custom_fields": [{k: v} for k, v in fields.items()]}}), "asset")

    def update_asset(self, asset: dict[str, Any], fields: dict[str, Any], name: str | None = None) -> dict[str, Any]:
        """Sends the current values together with the new ones, so nothing already in the asset is cleared."""
        if not asset.get("id") or not asset.get("company_id"):
            raise ValueError("refusing to update an asset without an id")
        merged = {field_key(f["label"]): f.get("value") for f in asset.get("fields") or [] if f.get("label")}
        merged.update({field_key(k): v for k, v in fields.items()})
        keep = {k: asset.get(k) for k in ("asset_layout_id", "company_id", "slug", "primary_serial", "primary_model", "primary_mail", "primary_manufacturer") if asset.get(k)}
        return unwrap(self.request("PUT", f"/companies/{int(asset['company_id'])}/assets/{int(asset['id'])}",
                                   json={"asset": {**keep, "name": name or asset["name"], "custom_fields": [{k: v} for k, v in merged.items()]}}), "asset")

    def archive(self, kind: str, id: int, company_id: int | None = None) -> None:
        path = {"Asset": f"/companies/{company_id}/assets/{int(id)}", "Article": f"/articles/{int(id)}",
                "AssetPassword": f"/asset_passwords/{int(id)}", "Company": f"/companies/{int(id)}"}[kind]
        self.request("PUT", f"{path}/archive")

    # ---------- files ----------
    def upload(self, kind: str, id: int, file: Entry, name: str | None = None) -> dict[str, Any]:
        if not id:
            raise ValueError("refusing to upload a file without a target")
        with file.open() as stream:
            return unwrap(self.request("POST", "/uploads", data={"upload[uploadable_id]": str(id), "upload[uploadable_type]": kind},
                                       files={"file": (name or file.name, stream, mimetypes.guess_type(file.name)[0] or "application/octet-stream")}), "upload")

    def public_photo(self, name: str, content: bytes, mime: str, article_id: int) -> str:
        """Uploads an image and returns its host-free address."""
        reply = self.request("POST", "/public_photos", data={"record_id": str(article_id), "record_type": "Article"}, files={"photo": (name, content, mime)})
        url = path_of((reply.get("public_photo") or reply).get("url"))
        if not url:
            raise ApiError(200, "Hudu returned no address for the image")
        return url
