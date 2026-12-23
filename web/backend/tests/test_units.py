from __future__ import annotations

import io
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from random import Random
from typing import Any

import pytest
from conftest import FakeCloud
from cryptography.exceptions import InvalidTag
from hudutools.worker import export, text
from hudutools.worker.content import Links, parse, render
from hudutools.worker.engine import StageFailed
from hudutools.worker.stages.files import best_file
from hudutools.worker.store import Store


def test_unique_names_avoid_real_ones() -> None:
    assert text.unique_names([("1", "A"), ("2", "a "), ("3", "A-1"), ("4", "A")]) == {"1": "A", "2": "a-2", "3": "A-1", "4": "A-3"}


@pytest.mark.parametrize(("value", "result"), [("2024-02-30", None), ("2024-02-29T01:02:03Z", "02/29/2024"), ("", None), (None, None), ("0001-01-01", None), ("12/31/2020", "12/31/2020"), ("soon", None)])
def test_day(value: str | None, result: str | None) -> None:
    assert text.day(value) == result


def test_small_helpers() -> None:
    assert text.singular("Backups") == text.singular("backup") and text.singular("Policies") == text.singular("Policy") and text.singular("Address") == "address"
    assert text.kind_of("FlexibleAssetType: 12") == "flexible_assets" and text.kind_of("Companies") == "organizations" and text.kind_of("Checklists") is None
    assert text.otp_secret("jbsw y3dp ehpk 3pxp") == "JBSWY3DPEHPK3PXP" and text.otp_secret("not valid!") is None and text.otp_secret("") is None
    assert not text.is_yes("") and not text.is_yes("No") and text.is_yes("Yes")
    assert text.file_key("12345678-R\u00e9sum\u00e9 & plan-20240102030405.pdf") == text.file_key("resume and plan.pdf")


def test_links(tmp_path: Path) -> None:
    store = Store(tmp_path / "s.sqlite")
    store.put("documents", 7, "Article", 70, "Doc", url="/kba/doc", locator="DOC-1-7")
    store.put("flexible_assets", 8, "Asset", 80, "Thing", url="/a/thing")
    links = Links(store, "https://docs.example.com", ["help.example.org"])
    for url in ("https://x.itglue.com/1/docs/7", "https://x.eu.itglue.com/DOC-1-7?a=b", "https://help.example.org/1/docs/7#p", "/DOC-1-7"):
        assert links.target(url) == "/kba/doc", url
    for url in ("https://x.itglue.com/1/assets/5-type/records/8", "https://x.itglue.com/1/assets/8"):
        assert links.target(url) == "/a/thing", url
    assert links.target("https://itglue.com.evil.example/1/docs/7") is None and links.target("https://x.itglue.com/1/docs/9") is None
    assert links.rewrite_text("See https://x.itglue.com/1/docs/7, or https://x.itglue.com/1/docs/9.") == ("See https://docs.example.com/kba/doc, or https://x.itglue.com/1/docs/9.", ["https://x.itglue.com/1/docs/9"])
    assert render(parse("a &lt;b&gt; <p>\u00e9</p>")) == "a &lt;b&gt; <p>\u00e9</p>"


def archive(files: dict[str, bytes], cloud: FakeCloud, folder: Path, **options: int) -> export.Export:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, content in files.items():
            z.writestr(name, content, **options)
    raw = data.getvalue()
    size = export.store_archive(cloud, cloud.key, (raw[i:i + 777] for i in range(0, len(raw), 777)))
    assert size == len(raw) and not any(b"PK" + bytes([3, 4]) in f for f in cloud.files.values())
    return export.Export(export.Archive(cloud, cloud.key, size), folder)


@pytest.mark.parametrize("kind", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_remote_archive_gives_back_every_byte(tmp_path: Path, cloud: FakeCloud, monkeypatch: pytest.MonkeyPatch, kind: int) -> None:
    monkeypatch.setattr(export, "CHUNK", 100)
    monkeypatch.setattr(export, "KEPT_CHUNKS", 3)
    random = Random(1)
    files = {f"account/documents/DOC-1-{n} x/{n}.bin": random.randbytes(size) + b"a" * size for n, size in enumerate([0, 1, 99, 100, 101, 3200, 9999])} | {"account/passwords.csv": b"id,name\n1,x\n"}
    found = archive(files, cloud, tmp_path, compress_type=kind)
    assert len(cloud.files) > 3 and len(found.files) == len(files)
    for name, content in files.items():
        entry = found.file(name.removeprefix("account/"))
        assert entry and entry.read_bytes() == content and entry.size == len(content)
        with entry.open() as stream:
            assert stream.read() == content
    assert found.rows("passwords.csv") == [{"id": "1", "name": "x"}] and found.document_folders()["DOC-1-3"].name == "DOC-1-3 x"
    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(lambda e: len(e.read_bytes()) == e.size, list(found.files.values()) * 5))


def test_changed_or_moved_parts_are_noticed(tmp_path: Path, cloud: FakeCloud, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(export, "CHUNK", 100)
    found = archive({"a.csv": b"x" * 20_000}, cloud, tmp_path)
    cloud.files["export/000000"], cloud.files["export/000001"] = cloud.files["export/000001"], cloud.files["export/000000"]
    with pytest.raises(InvalidTag):
        found.file("a.csv").read_bytes()  # type: ignore[union-attr]


def test_export_paths_outside_are_refused(tmp_path: Path, cloud: FakeCloud) -> None:
    for name in ("../../evil.txt", "/etc/evil.txt", "a/../../evil.txt"):
        with pytest.raises(StageFailed):
            archive({name: b"x"}, cloud, tmp_path)


def test_damaged_export_is_refused(tmp_path: Path, cloud: FakeCloud) -> None:
    size = export.store_archive(cloud, cloud.key, iter([b"not a zip" * 100]))
    with pytest.raises(StageFailed):
        export.Export(export.Archive(cloud, cloud.key, size), tmp_path)


def test_progress_survives_the_container(tmp_path: Path, cloud: FakeCloud) -> None:
    store = Store(tmp_path / "a.sqlite", cloud)
    store.start_run("run-1")
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(lambda n: (store.put("documents", n, "Article", n + 1, f"Doc {n}", note=n), store.mark_done("content:documents", n), store.link("Article", n + 1, "organizations", [1, 2])), range(300)))
    store.put_raw("documents", [{"id": "5", "attributes": {"name": "Secret plan"}}], "page 1")
    store.mark_done("read:documents", "all")
    store.set("export_id", 9)
    store.drop("documents", 7)
    after = Store(tmp_path / "b.sqlite", cloud)
    after.start_run("run-1")
    assert after.items("documents") == store.items("documents") and len(after.items("documents")) == 299 and sorted(after.links()) == sorted(store.links())
    assert after.raw("documents") == store.raw("documents") and after.is_done("read:documents", "all") and after.is_done("content:documents", 8) and not after.is_done("content:documents", 7)
    assert not any(b"Secret plan" in f for f in [*cloud.files.values(), (tmp_path / "b.sqlite").read_bytes()])
    after.start_run("run-2")  # reads IT Glue again, remembers what is in Hudu
    last = Store(tmp_path / "c.sqlite", cloud)
    assert not cloud.files and not last.is_done("read:documents", "all") and last.get("export_id") is None and len(last.items("documents")) == 299


def test_a_change_that_was_not_saved_stops_the_thread(tmp_path: Path, cloud: FakeCloud) -> None:
    store = Store(tmp_path / "a.sqlite", cloud)
    cloud.save = lambda changes: (_ for _ in ()).throw(RuntimeError("no database"))  # type: ignore[method-assign]
    store.saver.send = cloud.save  # type: ignore[union-attr]
    with pytest.raises(RuntimeError):
        store.put("documents", 1, "Article", 1, "x")


def test_best_file_does_not_guess() -> None:
    files: Any = [export.Entry(None, zipfile.ZipInfo(), PurePosixPath("attachments/x", record, "scan.pdf"), Path())  # type: ignore[arg-type]
                  for record in ("1", "2")]
    assert best_file({"name": "scan.pdf"}, "2", files) == files[1]
    assert best_file({"name": "scan.pdf"}, "3", files) is None
    assert best_file({"name": "other.pdf"}, "2", files) is None
