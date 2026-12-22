# Configuration guide

Generated from `Migration/Migration.Settings.ps1` by `tools/New-ConfigurationDoc.ps1`. Do not edit by hand.

Every setting is set in the guided setup: it runs the first time you start the script, and afterwards from the menu
(**4) Change settings**, then a section, or "Everything, including advanced options"). Answers are saved to
`%APPDATA%\HuduMigration\settings.json` (Windows) or `~/.config/HuduMigration/settings.json`. Secrets are stored
encrypted for the user and machine that saved them and are never printed. There are no other places to configure the
migration: no environment variables, no settings scripts, no command-line options (except `-Unattended` for scheduled runs).

## Connections

| Setting | Type | Default | Asked | Purpose |
|---|---|---|---|---|
| `HuduBaseDomain` | Url |  | always | Hudu base URL (e.g. https://yourinstance.huducloud.com). **Required.** |
| `HuduAPIKey` | Secret |  | always | Hudu API key (Admin > API Keys; needs password access). **Required.** |
| `HuduApiSource` | Choice: Gallery / Fork | Gallery | Everything / advanced | HuduAPI module source (Gallery = latest stable from PSGallery; Fork = Hudu GitHub fork). |
| `ITGURL` | Url |  | always | IT Glue URL (e.g. https://your-company.itglue.com). **Required.** |
| `ITGCustomDomains` | String |  | Everything / advanced | Other IT Glue hostnames to rewrite links for, comma separated (custom branded domains), or blank. |
| `ITGAPIEndpoint` | Choice: https://api.itglue.com / https://api.eu.itglue.com / https://api.au.itglue.com | https://api.itglue.com | always | IT Glue API endpoint for your region. **Required.** |
| `ITGKey` | Secret |  | always | IT Glue API key (password access only needed for passwords missing from passwords.csv). **Required.** |

## Files

| Setting | Type | Default | Asked | Purpose |
|---|---|---|---|---|
| `ITGLueExportPath` | Path |  | always | Folder of the extracted IT Glue export (contains organizations.csv, documents.csv, passwords.csv). **Required.** |
| `MigrationLogs` | Path |  | always | Folder for migration logs and progress (press Enter for the default). |
| `SslCertificatesCsv` | String |  | Everything / advanced | SSL certificates CSV in the export (blank = the one CSV whose name contains "ssl"). |

## Knowledge base

| Setting | Type | Default | Asked | Purpose |
|---|---|---|---|---|
| `InternalCompany` | String |  | always | Exact name of the IT Glue organization that is your own company. **Required.** |
| `PlaceInternalDocsInInternalCompany` | Bool | false | always | Keep your company's documents under that company (No = move them to the Global KB). |
| `GlobalKBFolder` | Choice: n / y | n | when it applies | Put Global KB documents into a subfolder named after your company. |
| `IncludeIgnoredFirstArticleDirectory` | Bool | false | Everything / advanced | Keep the top-level export folder when recreating article folders. |

## What to migrate

| Setting | Type | Default | Asked | Purpose |
|---|---|---|---|---|
| `ImportCompanies` | Bool | true | always | Companies. |
| `ImportLocations` | Bool | true | always | Locations. |
| `ImportDomains` | Bool | true | always | Domains (as Hudu websites). |
| `DisableWebsiteMonitoring` | Bool | true | when it applies | Leave website monitoring off for migrated websites. |
| `ImportConfigurations` | Bool | true | always | Configurations. |
| `SplitConfigurations` | Bool | false | when it applies | One Hudu layout per configuration type (No = a single Configurations layout). |
| `ImportConfigInterfaces` | Bool | false | when it applies | Configuration interfaces into IPAM (slow). |
| `ImportContacts` | Bool | true | always | Contacts. |
| `ImportFlexibleAssetLayouts` | Bool | true | always | Flexible asset layouts. |
| `ImportFlexibleAssets` | Bool | true | always | Flexible assets. |
| `ImportArticles` | Bool | true | always | Documents (as Hudu articles). |
| `ImportPasswords` | Bool | true | always | Passwords. |
| `importPasswordFolders` | Bool | false | always | Password folders (needs an IT Glue JWT at run time). |
| `GlobalPasswordFolderMode` | Bool | true | when it applies | Create password folders globally (No = per company). |
| `companyPasswordFolderAttributionMove` | Bool | true | when it applies | Move folders whose passwords all belong to one company into that company. |
| `FolderNamingMode` | Choice: Name Based on Full Path with Delimiter / Name Based on Root-Level-Directory / Name Based on Current/Leaf-Level Directory | Name Based on Full Path with Delimiter | when it applies | Hudu has one folder level; name nested IT Glue password folders by. |
| `ImportSslCertificates` | Bool | true | always | SSL certificates from the export CSV, into the HuduCertificateBot layout (skipped when the export has no SSL CSV). |
| `importChecklists` | Bool | false | always | Checklists (needs an IT Glue JWT at run time). |

## Naming

| Setting | Type | Default | Asked | Purpose |
|---|---|---|---|---|
| `ConPromptPrefix` | String |  | always | Prefix for configuration layout names (e.g. ITGlue-), or blank. |
| `FAPromptPrefix` | String |  | always | Prefix for flexible asset layout names (e.g. ITGlue-), or blank. |
| `ConImportAssetLayoutName` | String | People | when it applies | Hudu asset layout name for contacts (an existing layout with this name is used). |
| `LocImportAssetLayoutName` | String | Locations | when it applies | Hudu asset layout name for locations (an existing layout with this name is used). |
| `ConfigMigrationName` | String | Configurations | when it applies | Hudu asset layout name for configurations (the configuration prefix is added in front). |
| `IncludeITGlueID` | Bool | true | always | Add ITGlue ID / URL fields to Locations, Configurations and Contacts layouts (needed to match them on re-runs). |
| `LayoutCollisionPolicy` | Choice: Stop / Merge | Stop | always | When a Hudu layout with the target name already exists: Stop before migrating, or Merge (add missing fields, never remove). |
| `SslCertificatesLayoutName` | String | SSL Certificates | when it applies | Hudu asset layout name for SSL certificates (the layout HuduCertificateBot created). |
| `skipIntegratorLayouts` | Bool | false | always | Skip integrator layouts ("(auto)", "(Liongard)"). |

## Scope

| Setting | Type | Default | Asked | Purpose |
|---|---|---|---|---|
| `ScopedMigration` | Bool | false | always | Limit the migration to selected companies. |
| `ScopedCompanyITGIds` | StringList |  | when it applies | IT Glue organization IDs in scope, comma separated (blank = pick from a list when Companies first runs). |
| `MergedOrganizationTypes` | Bool | false | always | Put every company of some IT Glue organization types into one existing Hudu company. |
| `MergedOrganizationTypeNames` | StringList |  | when it applies | IT Glue organization type names to merge, comma separated (blank = pick from a list when Companies first runs). |
| `MergedOrganizationTargetCompanyId` | String |  | when it applies | Hudu company ID to put those companies into (blank = ask when Companies first runs). |

## Behaviour

| Setting | Type | Default | Asked | Purpose |
|---|---|---|---|---|
| `AllowEmptyPasswords` | Bool | true | Everything / advanced | Create passwords whose value is empty (vaulted) with a placeholder to fill later. |
| `allowSettingFlagsAndTypes` | Bool | false | Everything / advanced | Set Hudu flags / flag types during wrap-up. |
| `OptionalImageAnchorReplace` | Bool | true | Everything / advanced | Rewrite links to hosted images in articles. |
| `NonInteractive` | Bool | true | always | Run without pausing between stages. |
| `ResumePrevious` | Bool | true | always | Resume automatically (skip stages already completed in this migration). |

## Status webhook

| Setting | Type | Default | Asked | Purpose |
|---|---|---|---|---|
| `WebhookUrl` | Url |  | always | HTTPS URL to receive signed status updates per stage, or blank for none. |
| `WebhookSecret` | Secret |  | when it applies | Webhook signing secret (shared with the receiver; used for the HMAC-SHA256 signature). |

## Menu

- 1) **Start / continue the migration**: every enabled stage that has not completed yet, in order. Use it again after a stop or failure to carry on.
- 2) **Run specific stages**: pick stages by number or name; choose whether to only retry failed items; optionally limit to some companies (by name or IT Glue organization ID) or IT Glue item IDs.
- 3) **Fix failed items**: lists stages with failed items and retries only those.
- 4) **Change settings**: one section at a time, or everything including advanced options.
- 5) **Open the manual actions report**.
- 0) **Exit**: functions and state stay loaded in the PowerShell window.

The status table above the menu shows every stage, its last result, and how many items need fixing.

`-Unattended` (scheduled runs) skips the menu and runs option 1 without prompting; settings must already be complete.
