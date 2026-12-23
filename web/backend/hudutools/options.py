"""Migration options: one schema for the API, the wizard (via /api/v1/options-schema) and the worker."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class LayoutDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["merge", "separate"] = Field(description="merge = use the existing Hudu layout, only adding fields; separate = create a new layout")
    target: str = Field("", max_length=120, description="Hudu layout name to use. Blank = the default for the action")


GROUPS = {
    "Start": ("backup_confirmed", "autopilot"),
    "What to move": ("locations", "websites", "website_monitoring", "configurations", "split_configurations", "contacts", "flexible_assets", "skip_integrator_layouts", "documents", "passwords",
                     "empty_passwords", "ssl_certificates", "attachments", "relations", "archive"),
    "Your own company": ("internal_docs_to_global_kb", "internal_organization"),
    "Names and layouts": ("on_layout_collision", "layout_prefix", "contacts_layout", "locations_layout", "configurations_layout", "ssl_layout", "itglue_domains"),
    "Threads": ("itglue_threads", "hudu_threads", "delete_itglue_export"),
}


def _add_groups(schema: dict[str, Any]) -> None:
    for group, names in GROUPS.items():
        for name in names:
            schema["properties"][name]["x-group"] = group
    order = [name for names in GROUPS.values() for name in names]
    schema["properties"] = {k: schema["properties"][k] for k in [*order, *(k for k in schema["properties"] if k not in order)]}


class RunOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_add_groups)

    # Start checks
    backup_confirmed: bool = Field(False, title="Hudu backup taken", description="You have a current backup or snapshot of Hudu")
    autopilot: bool = Field(True, title="Self-driving", description="Start the migration as soon as the start checks pass, without waiting for a click")

    # Scope
    organization_ids: list[int] = Field(default_factory=list, max_length=20000, title="Organizations", description="IT Glue organizations to migrate. Empty = all")
    internal_organization: str = Field("", max_length=200, title="Internal company", description="IT Glue organization that is your own company. Only needed to move its documents to the Global KB")
    internal_docs_to_global_kb: bool = Field(False, title="Internal documents to Global KB", description="Put the internal company's documents in Hudu's Global KB")

    # What to migrate
    locations: bool = Field(True, title="Locations", description="Addresses of organizations, as assets")
    websites: bool = Field(True, title="Domains as websites", description="IT Glue domains become Hudu websites")
    website_monitoring: bool = Field(True, title="Website monitoring", description="Turn on SSL, DNS and Whois checks for websites this migration creates")
    configurations: bool = Field(True, title="Configurations", description="Devices and other configuration items, as assets")
    split_configurations: bool = Field(False, title="One layout per configuration type", description="For example Server and Workstation in place of one Configurations layout")
    contacts: bool = Field(True, title="Contacts", description="People at organizations, as assets")
    flexible_assets: bool = Field(True, title="Flexible assets", description="Each type becomes an asset layout")
    skip_integrator_layouts: bool = Field(True, title="Skip integration layouts", description="Skip flexible asset types whose name contains (auto) or (liongard)")
    documents: bool = Field(True, title="Documents", description="Become articles, with folders, images and working links")
    passwords: bool = Field(True, title="Passwords", description="With one-time code secrets, attached to the item they belong to")
    empty_passwords: Literal["skip", "placeholder"] = Field("skip", title="Passwords without a value", description="skip = report them; placeholder = create them with a marker value")
    ssl_certificates: bool = Field(True, title="SSL certificates", description="Into the layout used by HuduCertificateBot, when that layout exists")
    attachments: bool = Field(True, title="Attachments", description="Files on any item")
    relations: bool = Field(True, title="Related items", description="Relations between items")
    archive: bool = Field(True, title="Archive what was archived in IT Glue", description="Only items this migration created")

    # Names and layouts
    contacts_layout: str = Field("Contacts", min_length=1, max_length=120, title="Contacts layout", description="Name of the Hudu layout for contacts")
    locations_layout: str = Field("Locations", min_length=1, max_length=120, title="Locations layout", description="Name of the Hudu layout for locations")
    configurations_layout: str = Field("Configurations", min_length=1, max_length=120, title="Configurations layout", description="Name of the Hudu layout for configurations")
    ssl_layout: str = Field("SSL Certificates", min_length=1, max_length=120, title="SSL certificates layout", description="Name of the layout HuduCertificateBot made")
    layout_prefix: str = Field("", max_length=40, title="Layout prefix", description="Put in front of flexible asset and configuration layout names")
    on_layout_collision: Literal["ask", "merge", "separate"] = Field("ask", title="Layout already exists", description="ask = stop after the start checks and let you choose per layout")
    layout_decisions: dict[str, LayoutDecision] = Field(default_factory=dict, max_length=2000, title="Per-layout choices", description="Combine with an existing layout or keep apart, for each layout that looks alike")
    itglue_domains: list[str] = Field(default_factory=list, max_length=20, title="Custom IT Glue domains", description="Extra host names whose links are rewritten")

    # Threads
    itglue_threads: int = Field(8, ge=1, le=32, title="IT Glue threads", description="Threads reading from IT Glue")
    hudu_threads: int = Field(8, ge=1, le=32, title="Hudu threads", description="Threads writing to Hudu")
    delete_itglue_export: bool = Field(True, title="Delete the export afterwards", description="Remove the export this run created in IT Glue once it is downloaded")
