"""The whole migration against the mock APIs, in this process."""
from __future__ import annotations

import base64
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import FakeCloud
from hudutools.options import LayoutDecision, RunOptions
from hudutools.worker import __main__ as worker
from hudutools.worker import export


class FakeReporter:
    def __init__(self) -> None:
        self.issues: list[dict[str, Any]] = []

    def start(self, ctx: Any, stages: Any) -> None:
        self.ctx, self.stages = ctx, stages


def migrate(apis: SimpleNamespace, folder: Path, cloud: FakeCloud, run_id: str = "run-1", **options: Any) -> SimpleNamespace:
    reporter = FakeReporter()
    job = {"run_id": run_id, "mode": "migrate", "options": RunOptions(backup_confirmed=True, itglue_threads=4, hudu_threads=6, **options).model_dump(mode="json"),
           "hudu_url": apis.url, "itglue_region": "us", "hudu_key": apis.hudu_key, "itglue_key": apis.itg_key, "open_issues": [], "data_key": base64.b64encode(b"k" * 32).decode()}
    status, error = worker.run(reporter, job, folder, cloud)  # type: ignore[arg-type]
    return SimpleNamespace(status=status, error=error, issues=reporter.ctx.issues, stages={s.name: s for s in reporter.stages}, checks=reporter.ctx.checks,
                           meters=[*reporter.ctx.read_pool.meters, *reporter.ctx.write_pool.meters])


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(export, "POLL_SECONDS", 0)
    monkeypatch.setattr(export, "CHUNK", 1000)  # so that files cross the borders of chunks and parts


def rows(apis: SimpleNamespace, kind: str) -> list[dict[str, Any]]:
    return list(apis.hudu.rows[kind].values())


def named(apis: SimpleNamespace, kind: str, name: str) -> dict[str, Any]:
    found = [r for r in rows(apis, kind) if r["name"] == name]
    assert len(found) == 1, f"{name}: {len(found)}"
    return found[0]


def fields(asset: dict[str, Any]) -> dict[str, Any]:
    return {f["label"]: f["value"] for f in asset["fields"]}


def test_everything(apis: SimpleNamespace, tmp_path: Path, cloud: FakeCloud) -> None:
    existing = apis.hudu.add("companies", {"name": "example legal & tax"})
    dental_first = apis.hudu.add("companies", {"name": "Unrelated"})
    r = migrate(apis, tmp_path, cloud)
    failed = {n: (s.status, s.error) for n, s in r.stages.items() if s.status == "failed" or s.error}
    assert not failed, r.issues
    assert not [i for i in r.issues if i["kind"] in ("unexpected error", "refused")], r.issues

    # Companies: matched by cleaned name, repeated name numbered, notes and address carried over
    assert {c["name"] for c in rows(apis, "companies")} == {"example legal & tax", "Unrelated", "Example Dental", "Example Dental-1", "Example MSP"}
    dental = next(c for c in rows(apis, "companies") if c.get("address_line_1") == "1 Example Street")
    article = named(apis, "articles", "Server setup")
    assert "Call before visiting" in dental["notes"] and f'href="/kba/{article["id"]}"' in dental["notes"]
    assert dental_first["id"] != dental["id"] and "notes" not in existing

    # Assets: identity fields, links, list values that were not among the options, blank dates
    server = named(apis, "assets", "EX-SRV01")
    values = fields(server)
    assert values["ITGlue ID"] == "401" and values["Warranty Expires At"] == "12/31/2030" and values["Installed At"] is None
    assert json.loads(values["Location"]) == [{"id": named(apis, "assets", "Main Office")["id"], "name": "Main Office"}]
    assert f'href="/kba/{article["id"]}"' in values["Notes"]
    backup = named(apis, "assets", "Server backup")
    values = fields(backup)
    assert json.loads(values["Protects"])[0]["id"] == server["id"]
    assert json.loads(values["License"])[0]["id"] == named(apis, "assets", "Example Suite")["id"]
    assert json.loads(fields(named(apis, "assets", "Example Suite"))["Used By"])[0]["id"] == backup["id"]  # layouts link both ways
    assert values["Schedule"] == "Hourly" and values["Console Login"] == "Embedded-Passw0rd" and values["Verified"] == "true"
    sheet = named(apis, "uploads", "sheet.csv")
    assert f'href="/a/{server["id"]}"' in values["Notes"] and f'href="/a/{sheet["id"]}"' in values["Notes"]
    assert not [x for x in rows(apis, "asset_layouts") if x["name"] in ("Sync (auto)", "Unused")]
    assert [f["label"] for f in named(apis, "asset_layouts", "Backup")["fields"] if f.get("required")] == ["Name"]
    assert all(x["active"] for x in rows(apis, "asset_layouts"))

    # Articles: folder path, images (converted, extension added), links, no foreign host names
    assert article["company_id"] == dental["id"]
    servers = named(apis, "folders", "Servers")
    assert article["folder_id"] == servers["id"] and servers["parent_folder_id"] == named(apis, "folders", "How To")["id"]
    assert sorted(apis.hudu.photos) == ["1.png", "2.png"]
    text = article["content"]
    assert "wrong-host" not in text and "itglue.com" not in text and "caf\u00e9" in text and "https://www.example.org/x" in text and "<style" not in text
    assert "/public_photo/" in text and f'href="/kba/{named(apis, "articles", "Old guide")["id"]}"' in text and f'href="/a/{backup["id"]}"' in text
    assert "attached file" in named(apis, "articles", "price list.pdf")["content"]
    assert [i for i in r.issues if i["kind"] == "images missing"]

    # Passwords: parent, OTP, API fallback, vaulted one reported, embedded one not created twice
    admin = named(apis, "asset_passwords", "Admin")
    assert admin["passwordable_id"] == server["id"] and admin["otp_secret"] == "JBSWY3DPEHPK3PXP" and admin["description"] == f"Used on {apis.url}/a/{server['id']}."
    assert named(apis, "asset_passwords", "Not in export")["password"] == "Only-Via-Api"
    assert {p["name"] for p in rows(apis, "asset_passwords")} == {"Admin", "Registrar", "Not in export"}
    assert {i["item"] for i in r.issues if i["kind"] == "empty password"} == {"Vaulted"}

    # Files, websites
    assert {(u["uploadable_type"], u["name"]) for u in rows(apis, "uploads")} == {("Article", "sheet.csv"), ("Article", "price list.pdf"), ("Asset", "diagram.txt"), ("Asset", "weekly-report.txt")}
    assert {w["name"] for w in rows(apis, "websites")} == {"https://dental.example.com", "https://legal.example.com"} and not any(w["paused"] for w in rows(apis, "websites"))

    # Relations: once per pair although IT Glue reports both directions
    pairs = [frozenset([(x["fromable_type"], x["fromable_id"]), (x["toable_type"], x["toable_id"])]) for x in rows(apis, "relations")]
    assert len(pairs) == len(set(pairs)) == 5
    assert frozenset([("Asset", server["id"]), ("Article", article["id"])]) in pairs

    # Archiving
    assert named(apis, "assets", "EX-OLD01")["archived"] and named(apis, "articles", "Old guide")["archived"] and named(apis, "asset_passwords", "Registrar")["archived"]
    assert not server["archived"] and not article["archived"]

    # Work is spread over the threads and charged to them
    assert sum(m.busy_seconds for m in r.meters) > 0 and sum(1 for m in r.meters if m.hudu_calls) > 3 and sum(m.itglue_calls for m in r.meters) > 50


def test_second_run_adds_nothing(apis: SimpleNamespace, tmp_path: Path, cloud: FakeCloud) -> None:
    migrate(apis, tmp_path, cloud)
    before = {k: len(v) for k, v in apis.hudu.rows.items()}
    migrate(apis, tmp_path, cloud, run_id="run-2")
    assert {k: len(v) for k, v in apis.hudu.rows.items()} == before
    # Also without the saved progress: matching finds everything again
    migrate(apis, tmp_path, FakeCloud(), run_id="run-3")
    assert {k: len(v) for k, v in apis.hudu.rows.items()} == before


def test_never_overwrites_or_archives_what_was_there(apis: SimpleNamespace, tmp_path: Path, cloud: FakeCloud) -> None:
    company = apis.hudu.add("companies", {"name": "Example Dental"})
    page = apis.hudu.add("articles", {"name": "Existing page", "company_id": company["id"], "content": "<p>Written in Hudu</p>"})
    old = apis.hudu.add("articles", {"name": "Old guide", "company_id": company["id"], "content": "<p>Kept</p>"})
    mine = apis.hudu.add("asset_passwords", {"name": "Admin", "username": "admin", "company_id": company["id"], "password": "Set-In-Hudu"})
    r = migrate(apis, tmp_path, cloud)
    assert page["content"] == "<p>Written in Hudu</p>" and old["content"] == "<p>Kept</p>" and not old["archived"] and mine["password"] == "Set-In-Hudu"
    assert len([i for i in r.issues if i["kind"] == "existing article kept"]) == 2


def test_similar_layout_asks_then_merges(apis: SimpleNamespace, tmp_path: Path, cloud: FakeCloud) -> None:
    layout = apis.hudu.add("asset_layouts", {"name": "Backups", "active": True, "fields": [{"id": 1, "label": "Vendor", "field_type": "Text", "position": 1}, {"id": 2, "label": "Verified", "field_type": "Text", "position": 2}]})
    r = migrate(apis, tmp_path, cloud)
    assert r.status == "needs_input" and not rows(apis, "companies")
    assert [(c["key"], c["reason"], c["candidate"]) for c in r.checks["layouts"]] == [("flexible:11", "similar name", "Backups")]
    r = migrate(apis, tmp_path, cloud, layout_decisions={"flexible:11": LayoutDecision(action="merge")})
    assert r.status == "completed_with_issues"
    labels = [f["label"] for f in layout["fields"]]
    assert labels[:2] == ["Vendor", "Verified"] and "Schedule" in labels and "ITGlue ID" in labels
    assert not [x for x in rows(apis, "asset_layouts") if x["name"] == "Backup"]
    assert named(apis, "assets", "Server backup")["asset_layout_id"] == layout["id"]


def test_archived_company_blocks_the_start(apis: SimpleNamespace, tmp_path: Path, cloud: FakeCloud) -> None:
    apis.hudu.add("companies", {"name": "Example MSP", "archived": True})
    r = migrate(apis, tmp_path, cloud)
    assert r.status == "needs_input"
    check = next(c for c in r.checks["items"] if c["id"] == "companies")
    assert check["status"] == "error" and check["details"] == ["Example MSP"]


def test_failed_items_are_repeated_alone(apis: SimpleNamespace, tmp_path: Path, cloud: FakeCloud) -> None:
    del apis.itg.secrets["804"]  # the mock refuses it
    r = migrate(apis, tmp_path, cloud)
    assert r.status == "completed_with_issues" and [i for i in r.issues if i["item"] == "Not in export"]
    assert cloud.names("export") and cloud.names("raw")  # kept for the repeat, but not readable
    known = (b"Example-Passw0rd", b"Embedded-Passw0rd", b"JBSWY3DPEHPK3PXP", b"Example Dental", b"PK\x03\x04")
    kept = [*cloud.files.values(), *(f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())]
    assert not [d for d in kept if any(k in d for k in known[:3])] and not [d for d in cloud.files.values() if any(k in d for k in known)]
    assert not any(k.decode() in str(cloud.tables["items"]) + str(cloud.tables["connection_state"]) for k in known[:3])
    posts = {k: v for k, v in apis.hudu.calls.items() if k.startswith("POST")}
    apis.itg.secrets["804"] = "Fixed"
    asked = dict(apis.itg.calls) if hasattr(apis.itg, "calls") else {}
    r = migrate(apis, tmp_path, cloud)  # on an empty disk, like a new container
    assert named(apis, "asset_passwords", "Not in export")["password"] == "Fixed"
    assert not asked or apis.itg.calls.get("exports", 0) == asked.get("exports", 0)
    more = {k: v - posts.get(k, 0) for k, v in apis.hudu.calls.items() if k.startswith("POST") and v != posts.get(k, 0)}
    assert more == {"POST asset_passwords": 1}


def test_only_selected_organizations(apis: SimpleNamespace, tmp_path: Path, cloud: FakeCloud) -> None:
    migrate(apis, tmp_path, cloud, organization_ids=[102])
    assert [c["name"] for c in rows(apis, "companies")] == ["Example Legal & Tax"]
    assert {a["company_id"] for a in rows(apis, "assets")} == {rows(apis, "companies")[0]["id"]} and not rows(apis, "articles")


def test_split_configurations_and_global_kb(apis: SimpleNamespace, tmp_path: Path, cloud: FakeCloud) -> None:
    migrate(apis, tmp_path, cloud, split_configurations=True, internal_docs_to_global_kb=True, internal_organization="example msp", website_monitoring=False)
    assert {"Server", "Workstation"} <= {x["name"] for x in rows(apis, "asset_layouts")}
    assert "company_id" not in named(apis, "articles", "Handbook")
    assert all(w["paused"] and w["disable_ssl"] for w in rows(apis, "websites"))


@pytest.mark.parametrize(("resource_type", "owner"), [("Configuration", "EX-SRV02"), ("configurations", "EX-SRV02"), ("Flexible Asset", "Example Suite"), ("Something new", None), (None, None)])
def test_password_goes_to_the_right_kind_of_item(apis: SimpleNamespace, tmp_path: Path, cloud: FakeCloud, resource_type: str | None, owner: str | None) -> None:
    """A configuration and a flexible asset share the id 602."""
    server = copy.deepcopy(next(c for c in apis.itg.rows["configurations"] if str(c["id"]) == "401"))
    server["id"], server["attributes"]["name"] = "602", "EX-SRV02"
    apis.itg.rows["configurations"].append(server)
    password = next(x for x in apis.itg.rows["passwords"] if str(x["id"]) == "801")
    password["attributes"] |= {"resource-id": 602, "resource-type": resource_type}
    r = migrate(apis, tmp_path, cloud)
    attached = named(apis, "asset_passwords", "Admin").get("passwordable_id")
    assert attached == (named(apis, "assets", owner)["id"] if owner else None)
    assert bool([i for i in r.issues if i["kind"] == "owner missing" and i["item"] == "Admin"]) == (owner is None)


def test_password_is_not_attached_in_another_company(apis: SimpleNamespace, tmp_path: Path, cloud: FakeCloud) -> None:
    password = next(x for x in apis.itg.rows["passwords"] if str(x["id"]) == "804")  # of organization 102; configuration 401 is of 101
    password["attributes"] |= {"resource-id": 401, "resource-type": "Configuration"}
    r = migrate(apis, tmp_path, cloud)
    assert not named(apis, "asset_passwords", "Not in export").get("passwordable_id")
    assert [i for i in r.issues if i["kind"] == "owner missing" and i["item"] == "Not in export"]
