from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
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


def test_export_cannot_write_outside(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(export, "RESERVE", 0)
    with zipfile.ZipFile(tmp_path / "x.zip", "w") as z:
        z.writestr("../../evil.txt", "x")
    with pytest.raises(StageFailed):
        export.unpack(tmp_path / "x.zip", tmp_path / "export", b"k" * 32)
    assert not (tmp_path.parent / "evil.txt").exists()


def test_best_file_does_not_guess(tmp_path: Path) -> None:
    files = []
    for record in ("1", "2"):
        (tmp_path / record).mkdir()
        files.append(tmp_path / record / "scan.pdf")
        files[-1].write_text("x")
    assert best_file({"name": "scan.pdf"}, "2", files) == files[1]
    assert best_file({"name": "scan.pdf"}, "3", files) is None
    assert best_file({"name": "other.pdf"}, "2", files) is None
