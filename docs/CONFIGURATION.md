# Configuration guide

Generated from `Migration/Migration.Settings.ps1` by `tools/New-ConfigurationDoc.ps1`. Do not edit by hand.

Settings are asked by the guided setup on the first run (`-Setup` to re-run, `-AdvancedSetup` to include advanced ones) and saved to
`%APPDATA%\HuduMigration\settings.json` (Windows) or `~/.config/HuduMigration/settings.json`. A variable of the same name set in the session
(for example by dot-sourcing a settings script, or by the GUI) overrides the file for that run. Secrets are stored encrypted for the
user and machine that saved them and are never printed.

There is no separate API for this tool; every setting is a key in the settings JSON file and, where listed, a session variable.

## Connections

| Setting (file key) | Session variable(s) | Type | Default | Asked | Purpose |
|---|---|---|---|---|---|
| `HuduBaseDomain` | `$HuduBaseDomain` | Url |  | setup | Hudu base URL (e.g. https://yourinstance.huducloud.com). **Required.** |
| `HuduAPIKey` | `$HuduAPIKey` | Secret |  | setup | Hudu API key (Admin > API Keys; needs password access). **Required.** |
| `HuduApiSource` | `$HuduApiSourcePreference` | Choice: Gallery / Fork | Gallery | advanced setup | HuduAPI module source (Gallery = latest stable from PSGallery; Fork = Hudu GitHub fork). |
| `ITGURL` | `$ITGURL` | Url |  | setup | IT Glue URL (e.g. https://your-company.itglue.com). **Required.** |
| `ITGCustomDomains` | `$ITGCustomDomains` | String |  | advanced setup | Other IT Glue hostnames to rewrite links for, comma separated (custom branded domains), or blank. |
| `ITGAPIEndpoint` | `$ITGAPIEndpoint`, `$ITGBaseURI` | Choice: https://api.itglue.com / https://api.eu.itglue.com / https://api.au.itglue.com | https://api.itglue.com | setup | IT Glue API endpoint for your region. **Required.** |
| `ITGKey` | `$ITGKey` | Secret |  | setup | IT Glue API key (must have Password Access enabled). **Required.** |

## Files

| Setting (file key) | Session variable(s) | Type | Default | Asked | Purpose |
|---|---|---|---|---|---|
| `ITGLueExportPath` | `$ITGLueExportPath` | Path |  | setup | Folder of the extracted IT Glue export (contains organizations.csv, documents.csv, passwords.csv). **Required.** |
| `MigrationLogs` | `$MigrationLogs` | Path |  | setup | Folder for migration logs and progress (press Enter for the default). |

## Knowledge base

| Setting (file key) | Session variable(s) | Type | Default | Asked | Purpose |
|---|---|---|---|---|---|
| `InternalCompany` | `$InternalCompany` | String |  | setup | Exact name of the IT Glue organization that is your own company. **Required.** |
| `PlaceInternalDocsInInternalCompany` | `$PlaceInternalDocsInInternalCompany` | Bool | false | setup | Keep your company's documents under that company (No = move them to the Global KB). |
| `GlobalKBFolder` | `$GlobalKBFolder` | Choice: n / y | n | conditional | Put Global KB documents into a subfolder named after your company. |
| `IncludeIgnoredFirstArticleDirectory` | `$IncludeIgnoredFirstArticleDirectory` | Bool | false | advanced setup | Keep the top-level export folder when recreating article folders. |

## What to migrate

| Setting (file key) | Session variable(s) | Type | Default | Asked | Purpose |
|---|---|---|---|---|---|
| `ImportCompanies` | `$ImportCompanies` | Bool | true | setup | Companies. |
| `ImportLocations` | `$ImportLocations` | Bool | true | setup | Locations. |
| `ImportDomains` | `$ImportDomains` | Bool | true | setup | Domains (as Hudu websites). |
| `DisableWebsiteMonitoring` | `$DisableWebsiteMonitoring` | Bool | true | conditional | Leave website monitoring off for migrated websites. |
| `ImportConfigurations` | `$ImportConfigurations` | Bool | true | setup | Configurations. |
| `SplitConfigurations` | `$SplitConfigurations` | Bool | false | conditional | One Hudu layout per configuration type (No = a single Configurations layout). |
| `ImportConfigInterfaces` | `$ImportConfigInterfaces` | Bool | false | conditional | Configuration interfaces into IPAM (slow). |
| `ImportContacts` | `$ImportContacts` | Bool | true | setup | Contacts. |
| `ImportFlexibleAssetLayouts` | `$ImportFlexibleAssetLayouts` | Bool | true | setup | Flexible asset layouts. |
| `ImportFlexibleAssets` | `$ImportFlexibleAssets` | Bool | true | setup | Flexible assets. |
| `ImportArticles` | `$ImportArticles` | Bool | true | setup | Documents (as Hudu articles). |
| `ImportPasswords` | `$ImportPasswords` | Bool | true | setup | Passwords. |
| `importPasswordFolders` | `$importPasswordFolders` | Bool | false | setup | Password folders (needs an IT Glue JWT at run time). |
| `GlobalPasswordFolderMode` | `$GlobalPasswordFolderMode` | Bool | true | conditional | Create password folders globally (No = per company). |
| `companyPasswordFolderAttributionMove` | `$companyPasswordFolderAttributionMove` | Bool | true | conditional | Move folders whose passwords all belong to one company into that company. |
| `importChecklists` | `$importChecklists` | Bool | false | setup | Checklists (needs an IT Glue JWT at run time). |

## Naming

| Setting (file key) | Session variable(s) | Type | Default | Asked | Purpose |
|---|---|---|---|---|---|
| `ConPromptPrefix` | `$ConfigurationPrefix` | String |  | setup | Prefix for configuration layout names (e.g. ITGlue-), or blank. |
| `FAPromptPrefix` | `$FlexibleLayoutPrefix` | String |  | setup | Prefix for flexible asset layout names (e.g. ITGlue-), or blank. |
| `IncludeITGlueID` | `$IncludeITGlueID` | Bool | true | setup | Add ITGlue ID / URL fields to Locations, Configurations and Contacts layouts (needed to match them on re-runs). |
| `LayoutCollisionPolicy` | `$LayoutCollisionPolicy` | Choice: Stop / Merge | Stop | setup | When a Hudu layout with the target name already exists: Stop before migrating, or Merge (add missing fields, never remove). |
| `skipIntegratorLayouts` | `$skipIntegratorLayouts` | Bool | false | setup | Skip integrator layouts ("(auto)", "(Liongard)"). |

## Scope

| Setting (file key) | Session variable(s) | Type | Default | Asked | Purpose |
|---|---|---|---|---|---|
| `ScopedMigration` | `$ScopedMigration` | Bool | false | setup | Limit the migration to selected companies. |
| `ScopedCompanyITGIds` | `$ScopedCompanyITGIds` | StringList |  | advanced setup | IT Glue organization IDs in scope (blank = choose interactively on the first run). |
| `MergedOrganizationTypes` | `$MergedOrganizationTypes` | Bool | false | advanced setup | Merge some IT Glue organization types into one existing Hudu company. |

## Behaviour

| Setting (file key) | Session variable(s) | Type | Default | Asked | Purpose |
|---|---|---|---|---|---|
| `AllowEmptyPasswords` | `$AllowEmptyPasswords` | Bool | true | advanced setup | Create passwords whose value is empty (vaulted) with a placeholder to fill later. |
| `allowSettingFlagsAndTypes` | `$allowSettingFlagsAndTypes` | Bool | false | advanced setup | Set Hudu flags / flag types during wrap-up. |
| `OptionalImageAnchorReplace` | `$OptionalImageAnchorReplace` | Bool | true | advanced setup | Rewrite links to hosted images in articles. |
| `NonInteractive` | `$NonInteractive` | Bool | true | setup | Run without pausing between stages. |
| `ResumePrevious` | `$ResumePrevious` | Bool | true | setup | Resume automatically (skip stages already completed in this migration). |

## Status webhook

| Setting (file key) | Session variable(s) | Type | Default | Asked | Purpose |
|---|---|---|---|---|---|
| `WebhookUrl` | `$WebhookUrl` | Url |  | setup | HTTPS URL to receive signed status updates per stage, or blank for none. |
| `WebhookSecret` | `$WebhookSecret` | Secret |  | conditional | Webhook signing secret (shared with the receiver; used for the HMAC-SHA256 signature). |

## Command-line parameters

| Parameter | Purpose |
|---|---|
| `-Stages` | Run exactly these stages, even if completed before. `-ListStages` shows them. |
| `-Mode Full / Repair` | Full: match, create, backfill. Repair: only items recorded as failed. (Incremental is reserved.) |
| `-ITGIds` | Only these IT Glue item IDs (per stage: organizations, locations, assets, passwords, ...). |
| `-CompanyITGIds` | Only items of these IT Glue organizations. |
| `-SettingsPath` | Use this settings file instead of the default. |
| `-Setup / -AdvancedSetup` | Re-run the guided setup. |
| `-LoadOnly` | Load functions, settings and saved state; run nothing (then `Invoke-MigrationStage -Name ...`). |
| `-Unattended` | Never prompt; missing settings or choices are errors. |
| `-NoResume` | Run every planned stage even if completed before. |
| `-ListStages` | List stages and the setting that enables each. |
