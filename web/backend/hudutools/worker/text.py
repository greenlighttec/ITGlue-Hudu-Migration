"""Pure helpers: names, dates, file names, secrets, kinds."""
from __future__ import annotations

import html
import re
import unicodedata
from datetime import datetime
from typing import Any

IDENTITY_FIELDS = [
    {"label": "ITG Date Created", "field_type": "Date", "show_in_list": True, "position": 498},
    {"label": "ITG Date Last Updated", "field_type": "Date", "show_in_list": True, "position": 499},
    {"label": "Imported from ITGlue", "field_type": "Date", "show_in_list": False, "position": 500},
    {"label": "ITGlue URL", "field_type": "Text", "show_in_list": False, "position": 501},
    {"label": "ITGlue ID", "field_type": "Text", "show_in_list": False, "position": 502},
]

# IT Glue names of a thing (tag types, related items, export folders) -> our kind. None = known, but Hudu has no counterpart here.
_KINDS = {
    "flexibleasset": "flexible_assets", "flexibleassettype": "flexible_assets", "configuration": "configurations", "password": "passwords", "document": "documents",
    "contact": "contacts", "location": "locations", "organization": "organizations", "company": "organizations", "companie": "organizations",
    "domain": "domains", "website": "domains",
}
WITHOUT_COUNTERPART = {"documentfolder", "articlefolder", "checklist", "checklisttemplate", "tag", "ticket", "sslcertificate", "accountsuser", "user"}


def kind_of(name: str | None) -> str | None:
    key = re.sub(r"[^a-z]", "", (name or "").split(":")[0].lower())
    return _KINDS.get(key) or _KINDS.get(key.removesuffix("s"))


def norm(name: Any) -> str:
    """Comparison form of a name: entities decoded, spaces collapsed, case ignored."""
    return re.sub(r"\s+", " ", html.unescape(str(name or "")).replace("\xa0", " ")).strip().casefold()


def clean(name: Any) -> str:
    return re.sub(r"\s+", " ", html.unescape(str(name or "")).replace("\xa0", " ")).strip()


def unique_names(names: list[tuple[str, str]]) -> dict[str, str]:
    """[(id, name)] -> {id: name}, adding -1, -2 ... to repeated names without taking a name something else really has."""
    taken = {norm(n) for _, n in names}
    seen: set[str] = set()
    result: dict[str, str] = {}
    for id_, name in names:
        name = clean(name)
        if norm(name) in seen:
            n = 1
            while norm(f"{name}-{n}") in taken or norm(f"{name}-{n}") in seen:
                n += 1
            name = f"{name}-{n}"
        seen.add(norm(name))
        result[id_] = name
    return result


def singular(name: str) -> str:
    """Rough singular used only to notice look-alike layouts such as Backup and Backups."""
    words = re.sub(r"[^a-z0-9 ]", " ", norm(name)).split()
    return " ".join(re.sub(r"ies$", "y", w) if w.endswith("ies") else w.removesuffix("s") if len(w) > 3 and not w.endswith("ss") else w for w in words)


def day(value: Any) -> str | None:
    """Date as Hudu takes it (MM/DD/YYYY), or None when it is blank or not a date."""
    text = str(value or "").strip()
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", text)
    try:
        if match:
            parsed = datetime(*(int(p) for p in match.groups()))  # type: ignore[arg-type]
        else:
            parsed = datetime.strptime(text, "%m/%d/%Y")
    except ValueError:
        return None
    return parsed.strftime("%m/%d/%Y") if parsed.year >= 1000 else None


def otp_secret(value: Any) -> str | None:
    text = re.sub(r"\s", "", str(value or "")).upper().rstrip("=")
    return text if re.fullmatch(r"[A-Z2-7]{16,80}", text) else None


def is_yes(value: Any) -> bool:
    """`archived` columns: a blank cell means no."""
    return str(value or "").strip().lower() not in ("", "no", "false", "0")


def file_key(name: str, stem: bool = False) -> str:
    """The export changes punctuation, may add a file id in front and a timestamp at the end."""
    base, dot, ext = name.rpartition(".")
    text = (base if dot and base else name) if stem else name
    text = re.sub(r"^\d{5,}-", "", text)
    text = re.sub(r"-\d{8,14}(?=$|\.[^.]*$)", "", text)
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("&", " and ")).strip()


def table(rows: Any, columns: tuple[str, ...]) -> str:
    """Small HTML table, e.g. for the e-mail addresses of a contact."""
    if not rows:
        return ""
    head = "".join(f"<th>{html.escape(c.replace('-', ' ').title())}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(str(r.get(c) if r.get(c) is not None else ''))}</td>" for c in columns) + "</tr>" for r in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
