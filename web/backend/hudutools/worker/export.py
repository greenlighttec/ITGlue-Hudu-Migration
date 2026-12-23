"""Requests, downloads and unpacks the IT Glue export, and finds things in it."""
from __future__ import annotations

import csv
import io
import re
import shutil
import time
import zipfile
from pathlib import Path
from typing import Any

from ..crypto import seal, unseal
from .engine import Context, Stage, StageFailed
from .http import ApiError
from .meter import pause

csv.field_size_limit(2**31 - 1)
POLL_SECONDS = 20
RESERVE = 1024**3
SECRET_FILE = "passwords.csv"  # never written to disk readable


def get_export(ctx: Context, stage: Stage) -> None:
    root = ctx.folder / "export"
    if ctx.store.get("export_ready") and root.is_dir():
        stage.count("skipped")
        return
    ctx.read_pool.submit("Export from IT Glue", lambda: _fetch(ctx, stage, root)).result()


def _fetch(ctx: Context, stage: Stage, root: Path) -> None:
    api, store = ctx.itglue, ctx.store
    archive = ctx.folder / "export.zip"
    stage.count("total", 4)
    if not archive.is_file():
        export_id = store.get("export_id")
        if not export_id:
            attributes: dict[str, Any] = {"include-logs": False}
            if len(ctx.options.organization_ids) == 1:
                attributes["organization-id"] = ctx.options.organization_ids[0]
            try:
                export_id = api.post("/exports", "exports", attributes)["data"]["id"]
            except ApiError as exc:
                raise StageFailed(f"IT Glue did not start an export with this API key: {exc}. The key owner must be allowed to export the account.") from exc
            store.set("export_id", export_id)
        stage.count("done")
        while not (url := api.get(f"/exports/{export_id}")["data"]["attributes"].get("download-url")):
            for _ in range(POLL_SECONDS):
                ctx.check_stop()
                pause(1)
        stage.count("done")
        size_note: dict[str, float] = {"at": 0.0}

        def progress(got: int, size: int) -> None:
            if time.monotonic() - size_note["at"] > 2:
                size_note["at"] = time.monotonic()
                stage.title = f"Export from IT Glue ({got / 1024**2:,.0f}{f' of {size / 1024**2:,.0f}' if size else ''} MB)"
            if size and shutil.disk_usage(ctx.folder).free < size - got + RESERVE:
                raise StageFailed(f"Not enough disk space: the export is {size / 1024**3:.1f} GB")
        api.download(url, archive, progress, ctx.stop.is_set)
        ctx.check_stop()
        stage.title = "Export from IT Glue"
    stage.count("done")
    unpack(archive, root, ctx.shared["volume_key"])
    archive.unlink()
    store.set("export_ready", True)
    if ctx.options.delete_itglue_export and (export_id := store.get("export_id")):
        try:
            api.request("DELETE", f"/exports/{export_id}")
        except ApiError as exc:
            ctx.issue(stage.name, "export not deleted", f"IT Glue kept the export this run created: {exc}", key="delete", severity="warning", action="Delete it in IT Glue under Account > Export Data")
    stage.count("done")


def unpack(archive: Path, root: Path, key: bytes) -> None:
    shutil.rmtree(root, ignore_errors=True)
    partial = root.with_name("export.part")
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    base = partial.resolve()
    with zipfile.ZipFile(archive) as z:
        if sum(i.file_size for i in z.infolist()) > shutil.disk_usage(partial).free - RESERVE:
            raise StageFailed("Not enough disk space to unpack the export")
        for info in z.infolist():
            if info.flag_bits & 1:
                raise StageFailed("The export is password protected; exports made by this tool are not")
            target = (base / info.filename.replace("\\", "/")).resolve()
            if not target.is_relative_to(base):
                raise StageFailed("The export contains a file path outside its folder; it was not unpacked")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.name.lower() == SECRET_FILE:
                target.write_bytes(seal(z.read(info), key, SECRET_FILE))
                continue
            with z.open(info) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out, 1024 * 1024)
    partial.rename(root)


class Export:
    """The unpacked export. Its top folder is wherever the CSV files are."""

    def __init__(self, folder: Path, key: bytes) -> None:
        self.key = key
        root = folder / "export"
        if not root.is_dir():
            raise StageFailed("There is no export")
        first = min(root.rglob("*.csv"), key=lambda p: len(p.parts), default=None)
        self.root = first.parent if first else root

    def child(self, name: str) -> Path | None:
        return next((p for p in self.root.iterdir() if p.name.lower() == name.lower()), None)

    def rows(self, name: str) -> list[dict[str, str]]:
        path = self.child(name)
        if not path:
            return []
        data = path.read_bytes()
        if path.name.lower() == SECRET_FILE:
            data = unseal(data, self.key, SECRET_FILE)
        with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="", errors="replace") as f:
            return [{(k or "").strip().lower().replace("-", "_").replace(" ", "_"): v or "" for k, v in row.items() if isinstance(v, str) or v is None} for row in csv.DictReader(f)]

    def document_folders(self) -> dict[str, Path]:
        """locator -> folder of the document."""
        top = self.child("documents")
        found: dict[str, Path] = {}
        for path in top.rglob("*") if top else ():
            if path.is_dir() and (m := re.search(r"DOC-\d+-\d+", path.name)):
                found.setdefault(m[0], path)
        return found

    def folder_names(self, document: Path) -> list[str]:
        """Folders of a document below its organization."""
        top = self.child("documents")
        assert top
        return [p.strip() for p in document.relative_to(top).parts[1:-1] if p.strip()]

    def attachment_files(self) -> list[tuple[str, str, Path]]:
        """(type folder, IT Glue id, file) for attachments/<type>/<id>/..."""
        top = self.child("attachments")
        result = []
        for path in sorted(top.rglob("*")) if top else ():
            parts = path.relative_to(top).parts if top else ()
            if path.is_file() and len(parts) >= 3 and parts[1].isdigit():
                result.append((parts[0], parts[1], path))
        return result

    def upload_field_files(self) -> dict[str, list[Path]]:
        """'<type>-<field>' folder (compared by letters and digits only) -> files."""
        return {re.sub(r"[^a-z0-9]", "", p.name.lower()): [f for f in p.rglob("*") if f.is_file()]
                for p in self.root.iterdir() if p.is_dir() and "-" in p.name}


def open_export(ctx: Context) -> Export:
    return ctx.once("export", lambda: Export(ctx.folder, ctx.shared["volume_key"]))
