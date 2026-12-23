"""The IT Glue export: requested, then copied straight into Storage in encrypted parts. Later each thread reads only the file it needs
out of the remote archive, so the size of the export does not matter to the container."""
from __future__ import annotations

import csv
import io
import posixpath
import re
import tempfile
import threading
import time
import zipfile
import zlib
from bisect import bisect_left
from collections import OrderedDict, deque
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from typing import IO, Any, Protocol

from ..crypto import seal, unseal
from .engine import Context, ItemProblem, Stage, StageFailed
from .http import ApiError
from .meter import pause

csv.field_size_limit(2**31 - 1)
POLL_SECONDS = 20
CHUNK = 1024 * 1024           # encrypted on its own, so it can be read on its own
SEAL = 28                     # nonce and tag of each chunk
CHUNKS_PER_PART = 32          # 32 MB: below the 50 MB that every Supabase plan accepts
KEPT_CHUNKS = 64
MAX_IN_MEMORY = 1024**3


class Files(Protocol):
    def put(self, name: str, data: bytes) -> None: ...
    def get(self, name: str, start: int = 0, end: int | None = None) -> bytes: ...


# ---------- the encrypted copy ----------
def _part(number: int) -> str:
    return f"export/{number:06d}"


def store_archive(files: Files, key: bytes, blocks: Iterator[bytes]) -> int:
    """Encrypts and uploads while the download is still running. Never holds more than a few parts. Returns the size."""
    size = chunks = parts = 0
    buffer, part = bytearray(), bytearray()
    sending: deque[Future[None]] = deque()

    def add(data: bytes) -> None:
        nonlocal chunks, part, parts
        part += seal(data, key, f"export:{chunks}")
        chunks += 1
        if chunks % CHUNKS_PER_PART == 0:
            send()

    def send() -> None:
        nonlocal part, parts
        if len(sending) >= 4:
            sending.popleft().result()
        sending.append(pool.submit(files.put, _part(parts), bytes(part)))
        part, parts = bytearray(), parts + 1

    with ThreadPoolExecutor(4, thread_name_prefix="upload") as pool:
        for block in blocks:
            size += len(block)
            buffer += block
            while len(buffer) >= CHUNK:
                add(bytes(buffer[:CHUNK]))
                del buffer[:CHUNK]
        if buffer:
            add(bytes(buffer))
        if part:
            send()
        for future in sending:
            future.result()
    return size


class Archive:
    """Reads any range of the encrypted copy. Neighbouring small files share chunks, so the last ones are kept."""

    def __init__(self, files: Files, key: bytes, size: int) -> None:
        self.files, self.key, self.size = files, key, size
        self.kept: OrderedDict[int, bytes] = OrderedDict()
        self.lock = threading.Lock()

    def read(self, start: int, end: int) -> bytes:
        end = min(end, self.size)
        if start >= end:
            return b""
        first, last = start // CHUNK, (end - 1) // CHUNK
        with self.lock:
            have = {n: self.kept[n] for n in range(first, last + 1) if n in self.kept}
            for n in have:
                self.kept.move_to_end(n)
        n = first
        while n <= last:
            if n in have:
                n += 1
                continue
            stop = n + 1
            while stop <= last and stop not in have and stop // CHUNKS_PER_PART == n // CHUNKS_PER_PART:
                stop += 1
            have |= self._fetch(n, stop)
            n = stop
        data = b"".join(have[n] for n in range(first, last + 1))
        return data[start - first * CHUNK:end - first * CHUNK]

    def _fetch(self, first: int, stop: int) -> dict[int, bytes]:
        part = first // CHUNKS_PER_PART
        lengths = [min(CHUNK, self.size - n * CHUNK) + SEAL for n in range(first, stop)]
        offset = (first % CHUNKS_PER_PART) * (CHUNK + SEAL)
        blob = self.files.get(_part(part), offset, offset + sum(lengths))
        found, at = {}, 0
        for n, length in zip(range(first, stop), lengths, strict=True):
            found[n] = unseal(blob[at:at + length], self.key, f"export:{n}")
            at += length
        with self.lock:
            self.kept.update(found)
            while len(self.kept) > KEPT_CHUNKS:
                self.kept.popitem(last=False)
        return found


class _Seekable(io.RawIOBase):
    """Lets zipfile read the table of contents."""

    def __init__(self, archive: Archive) -> None:
        self.archive, self.at = archive, 0

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.at

    def seek(self, offset: int, whence: int = 0) -> int:
        self.at = {0: 0, 1: self.at, 2: self.archive.size}[whence] + offset
        return self.at

    def readinto(self, buffer: Any) -> int:
        data = self.archive.read(self.at, self.at + len(buffer))
        buffer[:len(data)] = data
        self.at += len(data)
        return len(data)


# ---------- files inside ----------
class Damaged(ItemProblem, ValueError):
    """Content that cannot be used. Also a ValueError, so one bad image does not stop its article."""


class Entry:
    """One file of the export. Its content is fetched when it is read."""

    def __init__(self, archive: Archive, info: zipfile.ZipInfo, path: PurePosixPath, scratch: Path) -> None:
        self.archive, self.info, self.path, self.scratch = archive, info, path, scratch
        self.name, self.stem, self.suffix, self.parts, self.size = path.name, path.stem, path.suffix, path.parts, info.file_size

    def __repr__(self) -> str:
        return f"Entry({self.path})"

    def blocks(self) -> Iterator[bytes]:
        header = self.archive.read(self.info.header_offset, self.info.header_offset + 30)
        if header[:4] != b"PK\x03\x04":
            raise Damaged("This file is damaged in the export", "Copy it from IT Glue by hand", kind="damaged file")
        at = self.info.header_offset + 30 + int.from_bytes(header[26:28], "little") + int.from_bytes(header[28:30], "little")
        end = at + self.info.compress_size
        inflate = zlib.decompressobj(-15) if self.info.compress_type == zipfile.ZIP_DEFLATED else None
        total = check = 0
        while at < end:
            block = self.archive.read(at, min(at + 8 * CHUNK, end))
            at += len(block)
            while block:
                out = inflate.decompress(block, 8 * CHUNK) if inflate else block
                block = inflate.unconsumed_tail if inflate else b""
                total += len(out)
                check = zlib.crc32(out, check)
                if total > self.size:
                    raise Damaged("This file is damaged in the export", "Copy it from IT Glue by hand", kind="damaged file")
                yield out
        if inflate and (rest := inflate.flush()):
            total += len(rest)
            check = zlib.crc32(rest, check)
            yield rest
        if total != self.size or check != self.info.CRC:
            raise Damaged("This file is damaged in the export", "Copy it from IT Glue by hand", kind="damaged file")

    def read_bytes(self) -> bytes:
        if self.size > MAX_IN_MEMORY:
            raise Damaged("This file is too large to be read at once", kind="file too large")
        return b"".join(self.blocks())

    def read_text(self) -> str:
        return self.read_bytes().decode("utf-8", "replace")

    def open(self) -> IO[bytes]:
        """For uploads: in memory when small, otherwise in a file on the container's disk that disappears when it is closed."""
        out = tempfile.SpooledTemporaryFile(max_size=16 * CHUNK, dir=self.scratch)
        for block in self.blocks():
            out.write(block)
        out.seek(0)
        return out  # type: ignore[return-value]


class Export:
    """The contents of the archive. Its top folder is wherever the CSV files are."""

    def __init__(self, archive: Archive, scratch: Path) -> None:
        found: dict[PurePosixPath, zipfile.ZipInfo] = {}
        folders: set[PurePosixPath] = set()
        try:
            with zipfile.ZipFile(io.BufferedReader(_Seekable(archive), CHUNK)) as z:
                infos = z.infolist()
        except zipfile.BadZipFile as exc:
            raise StageFailed("The export is not a readable archive") from exc
        for info in infos:
            if info.flag_bits & 1:
                raise StageFailed("The export is password protected; exports made by this tool are not")
            path = PurePosixPath(posixpath.normpath(info.filename.replace("\\", "/")))
            if path.is_absolute() or path.parts[:1] == ("..",):
                raise StageFailed("The export contains a file path outside its folder; it was not used")
            if info.is_dir():
                folders.add(path)
            elif info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise StageFailed("The export uses a kind of compression this tool cannot read")
            else:
                found[path] = info
        first = min((p for p in found if p.suffix.lower() == ".csv"), key=lambda p: (len(p.parts), str(p)), default=None)
        top = first.parent if first else PurePosixPath(".")

        def below(path: PurePosixPath) -> PurePosixPath | None:
            return path.relative_to(top) if path.is_relative_to(top) else None
        self.files = {p: Entry(archive, info, p, scratch) for path, info in sorted(found.items()) if (p := below(path))}
        self.folders = sorted({p for f in folders if (p := below(f)) and p.parts} | {parent for p in self.files for parent in p.parents if parent.parts})
        self._paths = sorted(self.files, key=lambda p: p.parts)
        self._keys = [p.parts for p in self._paths]

    def file(self, path: PurePosixPath | str) -> Entry | None:
        return self.files.get(PurePosixPath(posixpath.normpath(str(path))))

    def under(self, folder: PurePosixPath) -> list[Entry]:
        """All files below a folder, at any depth."""
        found, at = [], bisect_left(self._keys, folder.parts)
        while at < len(self._keys) and self._keys[at][:len(folder.parts)] == folder.parts:
            found.append(self.files[self._paths[at]])
            at += 1
        return found

    def _top(self, name: str) -> PurePosixPath | None:
        return next((f for f in self.folders if len(f.parts) == 1 and f.name.lower() == name), None)

    def lists(self) -> list[Entry]:
        return [e for p, e in self.files.items() if len(p.parts) == 1 and p.suffix.lower() == ".csv"]

    def rows(self, name: str) -> list[dict[str, str]]:
        entry = next((e for e in self.lists() if e.name.lower() == name.lower()), None)
        if not entry:
            return []
        with io.TextIOWrapper(io.BytesIO(entry.read_bytes()), encoding="utf-8-sig", newline="", errors="replace") as f:
            return [{(k or "").strip().lower().replace("-", "_").replace(" ", "_"): v or "" for k, v in row.items() if isinstance(v, str) or v is None} for row in csv.DictReader(f)]

    def document_folders(self) -> dict[str, PurePosixPath]:
        """locator -> folder of the document."""
        found: dict[str, PurePosixPath] = {}
        if top := self._top("documents"):
            for folder in self.folders:
                if folder.is_relative_to(top) and folder != top and (m := re.search(r"DOC-\d+-\d+", folder.name)):
                    found.setdefault(m[0], folder)
        return found

    def folder_names(self, document: PurePosixPath) -> list[str]:
        """Folders of a document below its organization."""
        return [p.strip() for p in document.parts[2:-1] if p.strip()]

    def attachment_files(self) -> list[tuple[str, str, Entry]]:
        """(type folder, IT Glue id, file) for attachments/<type>/<id>/..."""
        top = self._top("attachments")
        return [(e.parts[1], e.parts[2], e) for e in (self.under(top) if top else ()) if len(e.parts) >= 4 and e.parts[2].isdigit()]

    def upload_field_files(self) -> dict[str, list[Entry]]:
        """'<type>-<field>' folder (compared by letters and digits only) -> files."""
        return {re.sub(r"[^a-z0-9]", "", f.name.lower()): self.under(f) for f in self.folders if len(f.parts) == 1 and "-" in f.name}


def open_export(ctx: Context) -> Export:
    def load() -> Export:
        if not ctx.store.get("export_ready"):
            raise StageFailed("There is no export")
        return Export(Archive(ctx.files, ctx.shared["data_key"], ctx.store.get("export_size")), ctx.folder)
    return ctx.once("export", load)


# ---------- the stage ----------
def get_export(ctx: Context, stage: Stage) -> None:
    if ctx.store.get("export_ready"):
        stage.count("skipped")
        return
    ctx.read_pool.submit("Export from IT Glue", lambda: _fetch(ctx, stage)).result()


def _fetch(ctx: Context, stage: Stage) -> None:
    api, store = ctx.itglue, ctx.store
    stage.count("total", 4)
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
    shown = {"at": 0.0}

    def progress(got: int, size: int) -> None:
        ctx.check_stop()
        if time.monotonic() - shown["at"] > 2:
            shown["at"] = time.monotonic()
            stage.title = f"Export from IT Glue ({got / 1024**2:,.0f}{f' of {size / 1024**2:,.0f}' if size else ''} MB)"
    size = store_archive(ctx.files, ctx.shared["data_key"], api.download(url, progress))
    stage.title = "Export from IT Glue"
    stage.count("done")
    store.set("export_size", size)
    store.set("export_ready", True)
    open_export(ctx)  # a damaged archive is noticed here, while IT Glue still has the original
    if ctx.options.delete_itglue_export:
        try:
            api.request("DELETE", f"/exports/{export_id}")
        except ApiError as exc:
            ctx.issue(stage.name, "export not deleted", f"IT Glue kept the export this run created: {exc}", key="delete", severity="warning", action="Delete it in IT Glue under Account > Export Data")
    stage.count("done")
