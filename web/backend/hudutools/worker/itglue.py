"""IT Glue client (JSON:API)."""
from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx

from . import meter
from .http import ApiError, Client, Gate

REGIONS = {"us": "https://api.itglue.com", "eu": "https://api.eu.itglue.com", "au": "https://api.au.itglue.com"}
PAGE = 1000


class ITGlue(Client):
    calls_field = "itglue_calls"

    def __init__(self, region: str, key: str, **kwargs: Any) -> None:
        base = os.environ.get("ITGLUE_BASE_URL") or REGIONS[region]
        # Documented limit: 3000 calls per 5 minutes. A little is left for other users of the account.
        super().__init__(base, {"x-api-key": key, "Accept": "application/vnd.api+json"}, Gate(2800, 300), **kwargs)

    def get(self, path: str, **params: Any) -> dict[str, Any]:
        return self.request("GET", path, params=params)

    def post(self, path: str, kind: str, attributes: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", path, json={"data": {"type": kind, "attributes": attributes}}, headers={"Content-Type": "application/vnd.api+json"})

    def page(self, resource: str, number: int, params: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
        """One page and the total number of pages."""
        reply = self.get(f"/{resource}", **{"page[size]": PAGE, "page[number]": number, **params})
        rows = reply.get("data") or []
        meta = reply.get("meta") or {}
        total = meta.get("total-pages") or (number + 1 if len(rows) == PAGE else number)
        return rows, int(total)

    def pages(self, resource: str, max_items: int | None = None, **params: Any) -> Iterator[dict[str, Any]]:
        number, count = 1, 0
        while True:
            rows, total = self.page(resource, number, params)
            for row in rows:
                yield row
                count += 1
                if max_items and count >= max_items:
                    return
            if number >= total:
                return
            number += 1

    def count(self, resource: str, **params: Any) -> int | None:
        reply = self.get(f"/{resource}", **{"page[size]": 1, **params})
        return (reply.get("meta") or {}).get("total-count")

    def can_read_passwords(self) -> bool:
        """True when the key may show password values. An account without passwords counts as yes."""
        try:
            rows = self.get("/passwords", **{"page[size]": 1}).get("data") or []
            if not rows:
                return True
            return "password" in self.get(f"/passwords/{rows[0]['id']}", show_password="true")["data"]["attributes"]
        except ApiError as exc:
            if exc.status in (401, 403, 404):
                return False
            raise

    def download(self, url: str, target: Path, progress: Callable[[int, int], None], cancelled: Callable[[], bool]) -> None:
        """Downloads the export. The link is pre-signed, so the API key is not sent to it."""
        partial = target.with_suffix(".part")
        with httpx.stream("GET", url, timeout=120, follow_redirects=True) as reply:
            if reply.status_code != 200:
                raise ApiError(reply.status_code, f"the export download failed with status {reply.status_code}")
            size, got = int(reply.headers.get("content-length") or 0), 0
            with partial.open("wb") as out:
                for chunk in reply.iter_bytes(1024 * 1024):
                    if cancelled():
                        return
                    out.write(chunk)
                    got += len(chunk)
                    meter.current().bytes_in += len(chunk)
                    progress(got, size)
        if size and got != size:
            raise ApiError(0, f"the export download stopped at {got} of {size} bytes")
        partial.rename(target)
