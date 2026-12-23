"""Writes docs/security.md from controls.yaml and the generated tables in docs/guide.md from the code. --check only compares.
Run in backend/:  uv run python ../docs/render.py"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml
from hudutools.options import GROUPS, RunOptions

HERE = Path(__file__).parent


def security() -> str:
    data = yaml.safe_load((HERE / "controls.yaml").read_text())
    risks = yaml.safe_load((HERE.parent / ".trivyignore.yaml").read_text())["vulnerabilities"] or []
    out = ["# Security controls", "", "Generated from `controls.yaml` by `render.py`. This shows alignment with the frameworks. It is not a certification.", ""]
    for c in data["controls"]:
        out += [f"## {c['title']}", "", f"- **Protects:** {c['protects']}", f"- **How:** {c['how']}", f"- **Enforced in:** {c['layer']}", f"- **Test:** {c['test']}", ""]
    names = data["frameworks"]
    out += ["## Alignment matrix", "", "| Control | " + " | ".join(names.values()) + " |", "|---" * (len(names) + 1) + "|"]
    out += [f"| {c['title']} | " + " | ".join(", ".join(c["map"][k]) or "-" for k in names) + " |" for c in data["controls"]]
    out += ["", "HIPAA and PCI DSS are not mapped. Add them before a tenant whose documentation holds health or card data uses the tool.", "", "## Known gaps", "", *(f"- {g}" for g in data["known_gaps"]), "", "## Accepted vulnerabilities", ""]
    out += [f"- **{r['id']}**, accepted until {r['expired_at']}: {r['statement']}" for r in risks] or ["None."]
    return "\n".join(out) + "\n"


def options() -> str:
    schema = RunOptions.model_json_schema()
    out = []
    for group, names in {**GROUPS, "Chosen on their own pages": tuple(k for k in schema["properties"] if not any(k in n for n in GROUPS.values()))}.items():
        out += [f"**{group}**", "", "| Setting | API field | Default | Values | Purpose |", "|---|---|---|---|---|"]
        for name in names:
            p = schema["properties"][name]
            default = {True: "on", False: "off"}.get(p["default"], p["default"]) if isinstance(p.get("default"), bool) else p.get("default")
            values = ", ".join(p.get("enum", [])) or ("on, off" if p["type"] == "boolean" else f"{p.get('minimum')} to {p.get('maximum')}" if p["type"] == "integer" else {"string": "text", "array": "list", "object": "per layout"}[p["type"]])
            out.append(f"| {p.get('title', name)} | `{name}` | {default if default not in ('', None, [], {}) else '-'} | {values} | {p.get('description', '')} |")
        out.append("")
    return "\n".join(out)


def main() -> None:
    guide = (HERE / "guide.md").read_text()
    files = {HERE / "security.md": security(), HERE / "guide.md": re.sub(r"(<!-- options -->\n).*?(<!-- /options -->)", lambda m: m[1] + "\n" + options() + m[2], guide, flags=re.S)}
    old = [p.name for p, text in files.items() if not p.exists() or p.read_text() != text]
    if "--check" in sys.argv:
        sys.exit(f"Out of date: {', '.join(old)}. Run docs/render.py" if old else 0)
    for path, text in files.items():
        path.write_text(text)


main()
