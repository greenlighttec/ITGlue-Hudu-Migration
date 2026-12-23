"""The migration as a graph of stages. `needs`: that stage must not have failed. `after`: it must only have ended."""
from __future__ import annotations

from ..options import RunOptions
from .engine import Stage
from .export import get_export
from .stages import documents, entities, files, finish, passwords, read


def build(o: RunOptions) -> list[Stage]:
    assets, docs = o.flexible_assets, o.documents
    use_export = docs or o.passwords or assets or o.attachments or o.ssl_certificates
    existing = ("asset_stubs", "article_stubs", "configurations", "contacts", "locations", "passwords", "websites")
    return [
        Stage("read_organizations", "Read organizations", read.organizations),
        Stage("read_types", "Read flexible asset types", read.types, enabled=assets),
        Stage("read_locations", "Read locations", read.simple("locations")),
        Stage("read_contacts", "Read contacts", read.simple("contacts"), enabled=o.contacts),
        Stage("read_configurations", "Read configurations", read.simple("configurations"), enabled=o.configurations),
        Stage("read_domains", "Read domains", read.simple("domains"), enabled=o.websites),
        Stage("read_passwords", "Read passwords", read.simple("passwords"), enabled=o.passwords),
        Stage("read_flexible_assets", "Read flexible assets", read.flexible_assets, ("read_types",), enabled=assets),
        Stage("export", "Export from IT Glue", get_export, enabled=use_export),
        Stage("companies", "Companies", entities.companies, ("read_organizations", "read_locations")),
        Stage("core_layouts", "Layouts for locations, contacts, configurations", entities.core_layouts, ("read_organizations", "read_configurations"),
              enabled=o.locations or o.contacts or o.configurations),
        Stage("websites", "Websites", entities.websites, ("companies", "read_domains"), enabled=o.websites),
        Stage("locations", "Locations", entities.core_assets("locations"), ("companies", "core_layouts", "read_locations"), enabled=o.locations),
        Stage("contacts", "Contacts", entities.core_assets("contacts"), ("companies", "core_layouts", "read_contacts"), ("locations",), enabled=o.contacts),
        Stage("configurations", "Configurations", entities.core_assets("configurations"), ("companies", "core_layouts", "read_configurations"), ("locations",), enabled=o.configurations),
        Stage("flexible_layouts", "Flexible asset layouts", entities.flexible_layouts, ("read_flexible_assets",), ("core_layouts",), enabled=assets),
        Stage("asset_stubs", "Flexible assets", entities.asset_stubs, ("companies", "flexible_layouts"), enabled=assets),
        Stage("article_stubs", "Articles", documents.article_stubs, ("companies", "export"), enabled=docs),
        Stage("passwords", "Passwords", passwords.passwords, ("companies", "read_passwords"), ("export", "asset_stubs", "configurations", "contacts", "locations"), enabled=o.passwords),
        Stage("attachments", "Attachments", files.attachments, ("export",), existing, enabled=o.attachments),
        Stage("upload_fields", "Files of upload fields", files.upload_fields, ("export", "asset_stubs"), ("attachments",), enabled=o.attachments and assets),
        Stage("asset_fields", "Flexible asset fields", entities.asset_fields, ("asset_stubs",), (*existing, "export", "attachments", "upload_fields"), enabled=assets),
        Stage("article_content", "Article text and images", documents.article_content, ("article_stubs",), (*existing, "attachments", "upload_fields"), enabled=docs),
        Stage("password_notes", "Links in password notes", passwords.descriptions, ("passwords",), (*existing, "attachments", "upload_fields"), enabled=o.passwords),
        Stage("notes", "Company notes and links in notes", entities.notes, ("companies",), (*existing, "export", "attachments", "upload_fields"), enabled=True),
        Stage("certificates", "SSL certificates", files.certificates, ("companies", "export"), ("websites",), enabled=o.ssl_certificates),
        Stage("read_related", "Read related items", read.related, (), existing, enabled=o.relations),
        Stage("relations", "Related items", finish.relations, (), ("read_related", "asset_fields", "passwords", *existing), enabled=o.relations),
        Stage("archiving", "Archiving", finish.archiving, (), ("relations", "asset_fields", "article_content", "password_notes", "notes", "certificates", "attachments", "upload_fields"), enabled=o.archive),
    ]
