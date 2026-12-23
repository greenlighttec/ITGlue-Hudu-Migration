"""Stand-ins for IT Glue and Hudu with invented data. They enforce the rules that caused trouble in real migrations:
unique company names (archived ones included), no reversed duplicate relations, uploads need an existing target, rate limits.

IT Glue is served under /itglue, Hudu under /api/v1. `python tests/mock_apis.py` serves both on port 9000."""
from __future__ import annotations

import io
import itertools
import json
import os
import re
import threading
import zipfile
from collections import Counter
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from PIL import Image

ITG_KEY, HUDU_KEY = "ITG.example-key-000", "hudu-example-key-000"
HOST = "https://example.itglue.com"


def png(color: str = "navy", fmt: str = "PNG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (24, 24), color).save(out, fmt)
    return out.getvalue()


def row(kind: str, id: int, **attributes: Any) -> dict[str, Any]:
    return {"id": str(id), "type": kind, "attributes": {k.replace("_", "-"): v for k, v in attributes.items()}}


class ITGlueData:
    def __init__(self, scale: int = 1) -> None:
        orgs = {101: "Example Dental", 102: "Example  Legal &amp; Tax", 103: "Example MSP", 104: "Example Dental"}
        self.rows: dict[str, list[dict[str, Any]]] = {"organizations": [
            row("organizations", i, name=n, short_name=n[:7], organization_type_name="Customer", organization_status_name="Active", resource_url=f"{HOST}/{i}",
                alert="Call before visiting" if i == 101 else None, quick_notes=f'<p>See <a href="{HOST}/101/docs/7001">setup</a></p>' if i == 101 else None) for i, n in orgs.items()]}

        def item(kind: str, id: int, org: int, **a: Any) -> dict[str, Any]:
            section = f"assets/{a['flexible_asset_type_id']}-type/records" if "flexible_asset_type_id" in a else kind
            return row(kind, id, organization_id=org, organization_name=orgs[org], resource_url=f"{HOST}/{org}/{section}/{id}", created_at="2020-01-02T03:04:05.000Z", updated_at="2021-02-03T04:05:06.000Z", **a)
        self.rows["locations"] = [item("locations", 201, 101, name="Main Office", primary=True, address_1="1 Example Street", city="Sampletown", region_name="Example State", country_name="Exampleland", phone="555-0100"),
                                  item("locations", 202, 102, name="Head Office", primary=True, address_1="2 Example Road")]
        self.rows["contacts"] = [item("contacts", 301, 101, name="Alex Example", first_name="Alex", last_name="Example", title="Manager", location_id=201, important=True,
                                      contact_emails=[{"label-name": "Work", "value": "alex@example.com", "primary": True}], contact_phones=[], notes=None),
                                 item("contacts", 302, 102, name="Sam Sample", first_name="Sam", last_name="Sample", contact_emails=[], contact_phones=[])]
        self.rows["configurations"] = [
            item("configurations", 401, 101, name="EX-SRV01", hostname="ex-srv01", primary_ip="192.0.2.10", configuration_type_name="Server", location_id=201, warranty_expires_at="2030-12-31", installed_at="",
                 notes=f'<p>Guide: <a href="{HOST}/101/docs/7001">here</a></p>', archived=False),
            item("configurations", 402, 101, name="EX-OLD01", configuration_type_name="Server", archived=True),
            *(item("configurations", 40000 + n, 102, name=f"EX-PC{n:04d}", configuration_type_name="Workstation", archived=False) for n in range(40 * scale))]
        self.rows["domains"] = [item("domains", 501, 101, name="dental.example.com"), item("domains", 502, 101, name="Dental.example.com"), item("domains", 503, 102, name="legal.example.com")]
        self.rows["flexible_asset_types"] = [row("flexible_asset_types", 11, name="Backup", icon="cloud"), row("flexible_asset_types", 12, name="Licensing", icon="key"),
                                             row("flexible_asset_types", 13, name="Sync (auto)", icon="key"), row("flexible_asset_types", 14, name="Unused", icon="key")]
        self.fields = {
            11: [("Name", "name", "Text", {"required": True}), ("Protects", "protects", "Tag", {"tag-type": "Configurations"}), ("License", "license", "Tag", {"tag-type": "FlexibleAssetType: 12"}),
                 ("Guides", "guides", "Tag", {"tag-type": "Documents"}), ("Console Login", "console-login", "Password", {}), ("Schedule", "schedule", "Select", {"default-value": "Daily\r\nWeekly"}),
                 ("Notes", "notes", "Textbox", {}), ("Report", "report", "Upload", {}), ("Started", "started", "Date", {}), ("Verified", "verified", "Checkbox", {}), ("Settings", "settings", "Header", {})],
            12: [("Product", "product", "Text", {}), ("Seats", "seats", "Number", {}), ("Renewal", "renewal", "Date", {"expiration": True}), ("Used By", "used-by", "Tag", {"tag-type": "FlexibleAssetType: 11"})],
            13: [("Name", "name", "Text", {})], 14: [("Name", "name", "Text", {})]}
        self.rows["flexible_assets"] = [
            item("flexible_assets", 601, 101, flexible_asset_type_id=11, name="Server backup", traits={
                "name": "Server backup", "protects": {"type": "Configurations", "values": [{"id": 401, "name": "EX-SRV01"}]}, "license": {"type": "FlexibleAssets", "values": [{"id": 602}]},
                "guides": {"type": "Documents", "values": [{"id": 7001}]}, "console-login": {"type": "Password", "values": [{"id": 802}]}, "schedule": "Hourly",
                "notes": f'<p>Open <a href="{HOST}/101/configurations/401">server</a> or <a href="{HOST}/attachments/9001">sheet</a></p>',
                "report": {"url": f"{HOST}/101/assets/11-backup/records/601/files/9102", "name": "weekly report.txt", "size": 12}, "started": "", "verified": True}),
            item("flexible_assets", 602, 101, flexible_asset_type_id=12, name="Example Suite", traits={"product": "Example Suite", "seats": "25", "renewal": "2031-05-01", "used-by": {"values": [{"id": 601}]}}),
            item("flexible_assets", 603, 101, flexible_asset_type_id=13, name="Skipped", traits={"name": "Skipped"})]
        self.rows["passwords"] = [
            item("passwords", 801, 101, name="Admin", username="admin", resource_id=401, resource_type="Configuration", notes=f"Used on {HOST}/101/configurations/401."),
            item("passwords", 802, 101, name="Backup console", username="backup", resource_id=601, resource_type="flexible-asset-traits"),
            item("passwords", 803, 101, name="Registrar", username="dns", resource_id=501, resource_type="domains", archived=True),
            item("passwords", 804, 102, name="Not in export", username="x"), item("passwords", 805, 102, name="Vaulted", username="y")]
        self.secrets = {"801": "Example-Passw0rd", "802": "Embedded-Passw0rd", "803": "Registrar-Passw0rd", "804": "Only-Via-Api", "805": ""}
        self.related = {"configurations/401": [("Document", 7001), ("Flexible Asset", 601), ("Checklist", 1)], "documents/7001": [("Configuration", 401)], "contacts/301": [("Configuration", 401)]}
        self.exports: dict[str, int] = {}

    def zip(self) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("organizations.csv", "id,name,quick_notes,alert\n101,Example Dental,,\n102,Example  Legal &amp; Tax,<p>From CSV</p>,\n")
            z.writestr("documents.csv", "id,organization,organization_id,name,locator,archived\n7001,Example Dental,101,Server setup,DOC-101-7001,\n7002,Example Dental,101,Old guide,DOC-101-7002,Yes\n"
                       "7003,Example MSP,103,Handbook,DOC-103-7003,No\n7004,Example Dental,101,Existing page,DOC-101-7004,No\n7005,Example Dental,101,price list.pdf,DOC-101-7005,No\n")
            z.writestr("passwords.csv", "id,organization,name,password,otp_secret\n801,Example Dental,Admin,Example-Passw0rd,JBSWY3DPEHPK3PXP\n802,Example Dental,Backup console,Embedded-Passw0rd,\n803,Example Dental,Registrar,Registrar-Passw0rd,bad otp\n")
            z.writestr("ssl-certificates.csv", "id,organization,name,host,certificate,notes\n1,Example Dental,dental.example.com,dental.example.com,QUJD,\n2,Example  Legal &amp; Tax,mail.example.com,mail.example.com,QUJD,\n")
            page = (f'<html><head><style>p{{}}</style></head><body><h1>Setup</h1><img src="7001/images/1"><img src="7001/images/2.bmp" data-src-original="7001/images/2.bmp"><img src="gone.png">'
                    f'<a href="{HOST}/DOC-101-7002">old</a> <a href="{HOST}/101/passwords/801">login</a> <a href="{HOST}/101/assets/11-backup/records/601">backup</a>'
                    f' <a href="{HOST}/attachments/9001">sheet</a> <a href="https://www.example.org/x">outside</a> caf\u00e9</body></html>')
            base = "Documents/Example Dental/How To/Servers/DOC-101-7001 Server setup"
            z.writestr(f"{base}/Server setup.html", page)
            z.writestr(f"{base}/7001/images/1", png())
            z.writestr(f"{base}/7001/images/2.bmp", png("red", "BMP"))
            z.writestr("Documents/Example Dental/DOC-101-7002 Old guide/Old guide.html", "<p>Old</p>")
            z.writestr("Documents/Example MSP/DOC-103-7003 Handbook/Handbook.html", "<p>Welcome</p>")
            z.writestr("Documents/Example Dental/DOC-101-7004 Existing page/Existing page.html", "<p>From IT Glue</p>")
            z.writestr("Documents/Example Dental/DOC-101-7005 price list.pdf/price list.pdf.html", "")
            z.writestr("attachments/documents/7001/sheet.csv", "a,b\n")
            z.writestr("attachments/documents/7005/price list.pdf", "%PDF-1.4 example")
            z.writestr("attachments/configurations/401/diagram.txt", "diagram")
            z.writestr("attachments/configurations/999999/lost.txt", "lost")
            z.writestr("Backup-Report/601/weekly-report.txt", "twelve bytes")
        return out.getvalue()


class HuduData:
    WRAP = {"companies": "company", "assets": "asset", "asset_layouts": "asset_layout", "articles": "article", "asset_passwords": "asset_password", "websites": "website", "folders": "folder",
            "relations": "relation", "uploads": "upload", "lists": "list"}

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.ids = itertools.count(1)
        self.rows: dict[str, dict[int, dict[str, Any]]] = {k: {} for k in self.WRAP}
        self.photos: list[str] = []
        self.calls: Counter[str] = Counter()

    def add(self, kind: str, values: dict[str, Any]) -> dict[str, Any]:
        id_ = next(self.ids)
        letter = {"articles": "/kba/", "companies": "/c/", "asset_passwords": "/passwords/", "websites": "/websites/"}.get(kind, "/a/")
        self.rows[kind][id_] = {"id": id_, "url": f"https://wrong-host.example.net{letter}{id_}", "archived": False, **values}
        return self.rows[kind][id_]


def create_app(itg: ITGlueData | None = None, hudu: HuduData | None = None) -> FastAPI:
    app = FastAPI()
    itg, hudu = itg or ITGlueData(int(os.environ.get("MOCK_SCALE", "1"))), hudu or HuduData()
    app.state.itg, app.state.hudu, app.state.faults = itg, hudu, Counter({"429": 1, "500": 1})
    app.state.itg_calls = Counter()
    if os.environ.get("MOCK_EXISTING"):
        hudu.add("asset_layouts", {"name": "Backups", "active": True, "fields": [{"id": 1, "label": "Vendor", "field_type": "Text", "position": 1}, {"id": 2, "label": "Notes", "field_type": "RichText", "position": 2}]})

    @app.api_route("/itglue/{path:path}", methods=["GET", "POST", "DELETE"])
    async def itglue(path: str, request: Request) -> Response:
        if request.headers.get("x-api-key") != ITG_KEY:
            return JSONResponse({"errors": [{"title": "Forbidden"}]}, 403)
        app.state.itg_calls[path.split("/")[0]] += 1
        q, parts = request.query_params, path.split("/")
        if path == "exports":
            if request.method == "GET":
                return JSONResponse({"data": []})
            itg.exports["1"] = 0
            return JSONResponse({"data": row("exports", 1, download_url=None)}, 201)
        if parts[0] == "exports":
            if request.method == "DELETE":
                itg.exports.pop(parts[1], None)
                return Response(status_code=200, content="{}")
            itg.exports[parts[1]] += 1
            return JSONResponse({"data": row("exports", 1, download_url=f"{request.base_url}export.zip")})
        if len(parts) == 4 and parts[2:] == ["relationships", "flexible_asset_fields"]:
            rows = [{"id": f"{parts[1]}{n:02d}", "type": "flexible-asset-fields", "attributes": {"name": f[0], "name-key": f[1], "kind": f[2], "order": n, "show-in-list": n < 4, **f[3]}} for n, f in enumerate(itg.fields[int(parts[1])], 1)]
        elif parts[-1] == "attachments":
            rows = [row("attachments", 9001, attachment_file_name="sheet.csv")] if parts[:2] == ["documents", "7001"] else []
        elif len(parts) == 2:
            found = next((r for r in itg.rows.get(parts[0], []) if r["id"] == parts[1]), None)
            if parts[0] == "documents":
                found = row("documents", int(parts[1]), name="x")
            if not found:
                return JSONResponse({"errors": [{"title": "Not found"}]}, 404)
            found = json.loads(json.dumps(found))
            if parts[0] == "passwords" and q.get("show_password") == "true":
                if parts[1] not in itg.secrets:
                    return JSONResponse({"errors": [{"title": "Forbidden"}]}, 403)
                found["attributes"]["password"] = itg.secrets[parts[1]]
            reply: dict[str, Any] = {"data": found}
            if q.get("include") == "related_items":
                reply["included"] = [{"id": str(n), "type": "related-items", "attributes": {"destination-type": t, "destination-id": i}} for n, (t, i) in enumerate(itg.related.get("/".join(parts), []))]
            return JSONResponse(reply)
        elif parts[0] == "flexible_assets" and "filter[flexible-asset-type-id]" not in q:
            return JSONResponse({"errors": [{"title": "filter required"}]}, 422)
        elif parts[0] in itg.rows:
            rows = itg.rows[parts[0]]
            if t := q.get("filter[flexible-asset-type-id]"):
                rows = [r for r in rows if str(r["attributes"]["flexible-asset-type-id"]) == t]
        else:
            return JSONResponse({"errors": [{"title": "Not found"}]}, 404)
        size, page = min(int(q.get("page[size]", 50)), 1000), int(q.get("page[number]", 1))
        return JSONResponse({"data": rows[(page - 1) * size:page * size], "meta": {"total-pages": max(1, -(-len(rows) // size)), "total-count": len(rows)}})

    @app.get("/export.zip")
    def export_zip(request: Request) -> Response:
        if "x-api-key" in request.headers:
            return Response("the API key must not be sent to the download address", 400)
        return Response(itg.zip(), media_type="application/zip")

    @app.get("/_state")
    def state() -> dict[str, Any]:
        return {"rows": {k: list(v.values()) for k, v in hudu.rows.items()}, "photos": hudu.photos, "calls": hudu.calls, "itglue_calls": app.state.itg_calls}

    def bad(message: str) -> JSONResponse:
        return JSONResponse({"error": message}, 422)

    @app.api_route("/api/v1/{path:path}", methods=["GET", "POST", "PUT"])
    async def hudu_api(path: str, request: Request) -> Response:
        if request.headers.get("x-api-key") != HUDU_KEY:
            return JSONResponse({"error": "Unauthorized"}, 401)
        parts, q, method = path.split("/"), request.query_params, request.method
        hudu.calls[f"{method} {re.sub(r'[0-9]+', '#', path)}"] += 1
        if method == "POST" and parts[0] == "companies" and app.state.faults["429"] > 0:
            app.state.faults["429"] -= 1
            return Response("Retry later\n", 429, headers={"Retry-After": "1"})
        if method == "GET" and parts[0] == "folders" and app.state.faults["500"] > 0:
            app.state.faults["500"] -= 1
            return JSONResponse({"error": "Internal"}, 500)
        if path == "api_info":
            return JSONResponse({"version": "2.41.0"})
        if path == "public_photos":
            form = await request.form()
            hudu.photos.append(form["photo"].filename)  # type: ignore[union-attr]
            return JSONResponse({"public_photo": {"url": f"https://wrong-host.example.net/public_photo/{len(hudu.photos)}"}})
        kind = parts[0]
        company = None
        if kind == "companies" and len(parts) > 2 and parts[2] == "assets":
            company, kind, parts = int(parts[1]), "assets", parts[2:]
        table, name = hudu.rows[kind], hudu.WRAP[kind]
        if method == "GET":
            if len(parts) > 1:
                found = table.get(int(parts[1]))
                return JSONResponse({name: found}) if found else JSONResponse({"error": "Not found"}, 404)
            rows = [r for r in table.values() if r["archived"] == (q.get("archived") == "true")] if kind not in ("lists", "relations", "uploads") else list(table.values())
            if q.get("asset_layout_id"):
                rows = [r for r in rows if str(r["asset_layout_id"]) == q["asset_layout_id"]]
            if kind == "lists":  # not paged, like Hudu
                return JSONResponse([{"id": r["id"], "name": r["name"]} for r in rows])
            size, page = min(int(q.get("page_size", 25)), 100), int(q.get("page", 1))
            return JSONResponse({kind: rows[(page - 1) * size:page * size]})
        if len(parts) == 3 and parts[2] == "archive":
            table[int(parts[1])]["archived"] = True
            return JSONResponse({name: table[int(parts[1])]})
        if kind == "uploads":
            form = await request.form()
            target = {"Asset": "assets", "Article": "articles", "AssetPassword": "asset_passwords", "Website": "websites", "Company": "companies"}[str(form["upload[uploadable_type]"])]
            if int(str(form["upload[uploadable_id]"])) not in hudu.rows[target]:
                return bad("Uploadable must exist")
            return JSONResponse({"upload": hudu.add("uploads", {"uploadable_type": form["upload[uploadable_type]"], "uploadable_id": int(str(form["upload[uploadable_id]"])), "name": form["file"].filename})})  # type: ignore[union-attr]
        values = (await request.json())[name]
        with hudu.lock:
            old = table.get(int(parts[1])) if len(parts) > 1 else None
            if len(parts) > 1 and not old:
                return JSONResponse({"error": "Not found"}, 404)
            if kind == "companies" and any(r["name"].lower() == values["name"].lower() and r is not old for r in table.values()):
                return bad("Name has already been taken")
            if kind == "relations":
                ends = {(values["fromable_type"], values["fromable_id"]), (values["toable_type"], values["toable_id"])}
                if any(ends == {(r["fromable_type"], r["fromable_id"]), (r["toable_type"], r["toable_id"])} for r in table.values()):
                    return bad("Fromable Can't create duplicate relations")
            if kind == "assets":
                layout = hudu.rows["asset_layouts"][values.get("asset_layout_id") or old["asset_layout_id"]]  # type: ignore[index]
                given = {re.sub(r"[\s_]+", "_", k.lower()): v for f in values.pop("custom_fields", []) for k, v in f.items()}
                fields = []
                for f in layout["fields"]:
                    value = given.pop(re.sub(r"[\s_]+", "_", f["label"].lower()), None)
                    if value is None and f.get("required"):
                        return bad(f"{f['label']} can't be blank")
                    if f["field_type"] == "AssetTag" and value:
                        for link in json.loads(value):
                            if hudu.rows["assets"][link["id"]]["asset_layout_id"] != f["linkable_id"]:
                                return bad("linked asset is in another layout")
                    if f["field_type"] == "ListSelect" and value and value not in [i["name"] for i in hudu.rows["lists"][f["list_id"]]["list_items"]]:
                        return bad(f"{value} is not in the list")
                    fields.append({"label": f["label"], "value": value})
                if given:
                    return bad(f"unknown fields {sorted(given)}")
                values["fields"] = fields
                values["company_id"] = company
            if kind == "lists":
                added = [{"id": next(hudu.ids), "name": i["name"]} for i in values.pop("list_items_attributes", [])]
                values["list_items"] = [*(old["list_items"] if old else []), *added]
            if kind == "asset_layouts":
                for f in values.get("fields", []):
                    f.setdefault("id", next(hudu.ids))
                    if f["field_type"] == "AssetTag" and f.get("linkable_id") not in table:
                        return bad("linkable must exist")
                if not old:
                    values["active"] = False
            if kind == "asset_passwords" and not old and not values.get("password"):
                return bad("Password can't be blank")
            if old:
                old.update(values)
                return JSONResponse({name: old})
            return JSONResponse({name: hudu.add(kind, values)})
    return app


if __name__ == "__main__":
    uvicorn.run(create_app(), host="0.0.0.0", port=9000, log_level="warning")
