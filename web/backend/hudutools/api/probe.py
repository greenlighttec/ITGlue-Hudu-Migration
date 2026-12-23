"""Live check of a pair of keys, used by the wizard before anything is saved."""
from __future__ import annotations

from typing import Any

from ..worker.http import ApiError
from ..worker.hudu import Hudu
from ..worker.itglue import ITGlue

MAX_ORGANIZATIONS = 5000


def probe(hudu_url: str, hudu_key: str, region: str, itglue_key: str) -> dict[str, Any]:
    result: dict[str, Any] = {"hudu_url": hudu_url, "hudu": {"ok": False}, "itglue": {"ok": False}, "organizations": []}
    with Hudu(hudu_url, hudu_key, timeout=20, attempts=1) as hudu:
        try:
            version = hudu.version()
            problem = hudu.password_access_problem()
            result["hudu"] = {"ok": problem is None, "version": version, "message": problem or f"Connected, Hudu {version}"}
        except ApiError as exc:
            result["hudu"]["message"] = "Hudu does not accept this API key" if exc.status in (401, 403) else f"Hudu: {exc}"
    with ITGlue(region, itglue_key, timeout=30, attempts=1) as itglue:
        try:
            orgs = list(itglue.pages("organizations", max_items=MAX_ORGANIZATIONS))
            result["organizations"] = sorted(({"id": int(o["id"]), "name": o["attributes"]["name"], "archived": "inactive" in str(o["attributes"].get("organization-status-name", "")).lower()} for o in orgs), key=lambda o: o["name"].lower())
            passwords = itglue.can_read_passwords()
            message = f"Connected, {len(orgs)} organizations"
            if not passwords:
                message += ". The key has no password access, so password values must come from the export"
            result["itglue"] = {"ok": True, "password_access": passwords, "message": message}
        except ApiError as exc:
            result["itglue"]["message"] = "IT Glue does not accept this API key in this region" if exc.status in (401, 403) else f"IT Glue: {exc}"
    return result
