# Migration runtime: architecture

`ITGlue-Hudu-Migration.ps1` is a thin orchestrator. The work lives in `Migration/`:

| File | Responsibility |
|---|---|
| `Migration/Migration.Core.ps1` | run context, state (memory → JSON log), manual actions, stage registry and runner, run manifest, resume |
| `Migration/Migration.Webhook.ps1` | signed status webhooks |
| `Migration/Migration.Settings.ps1` | settings schema, load order, guided setup, export checks, publishing settings to the session |
| `Migration/Migration.Engine.ps1` | matching (IT Glue ID → URL → name), create, backfill, repair for asset-backed items |
| `Migration/Stages/*.ps1` | one file per stage (wrap-up stages share `WrapUp.ps1`); each defines `Invoke-Stage<Name>` and registers itself |
| `Public/Sync-HuduLayoutFields.ps1`, `Public/Repair-HuduAssetPopulation.ps1` | append-only layout fields and list values; shared asset payload/write (also usable on their own for repairs) |

## Running

```powershell
. .\ITGlue-Hudu-Migration.ps1                                   # guided: setup on first run, then every enabled stage in order, resuming automatically
. .\ITGlue-Hudu-Migration.ps1 -Setup                            # re-run guided setup
. .\ITGlue-Hudu-Migration.ps1 -Stages Assets -Mode Repair       # retry failed items of one stage
. .\ITGlue-Hudu-Migration.ps1 -Stages Passwords -ITGIds 123,456 # only these IT Glue items
. .\ITGlue-Hudu-Migration.ps1 -Stages Contacts,Assets -CompanyITGIds 2539273
. .\ITGlue-Hudu-Migration.ps1 -LoadOnly                         # load functions, settings and state; run nothing
Invoke-MigrationStage -Name Assets -Mode Repair                 # after -LoadOnly
```

`-Stages` runs exactly the listed stages (even if completed before). Without it, every enabled stage runs in order and stages already completed in this migration are skipped.

## Modes

| Mode | Behaviour |
|---|---|
| `Full` (default) | match existing Hudu items; create the rest; backfill IT Glue ID/URL/dates on items matched by name |
| `Repair` | only items recorded as failed (`Update-Failed`, `Create-Failed`, no Hudu ID) are processed again |
| `Incremental` | reserved: will update items whose IT Glue `updated-at` is newer than `ITG Date Last Updated` / `Imported from ITGlue`; not implemented yet |

## Stage contract

```powershell
function Invoke-Stage<Name> { param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result) ... }   # update $Result counters
Register-MigrationStage -Number 30 -Name <Name> -Function Invoke-Stage<Name> -Requires @('Companies') -EnabledSetting ImportX
```

- Inputs: `Get-MigrationState -Name <State>` returns the in-memory value, else loads the JSON log, else (with `-Required`) throws a message naming the stage to run first.
- Outputs: `Save-MigrationState -Name <State> -Value $list` always writes the log (an empty array when there is nothing) and refreshes the session variable that the helper scripts read.
- Filtered runs (`-ITGIds`, `-CompanyITGIds`) change only the matching entries; the rest of the saved list is kept.
- Counters: `$Result.Created/Updated/Matched/Skipped/Failed` (`New-StageResult`, `Add-StageCount`).
- Manual actions: `Add-MigrationManualAction` appends to the session list, which is loaded from `ManualActions.json` before the first stage, so no stage overwrites another's entries.

Status per stage: `completed`, `completed_with_errors` (any item failed), `failed` (the stage threw), `skipped` (disabled, or already completed on resume). A `failed` stage stops the run unless the stage is marked `-ContinueOnFailure` (wrap-up stages).

## State files (unchanged names, readable by the old script)

| State | File | Session variable |
|---|---|---|
| Companies | `Companies.json` | `$MatchedCompanies` |
| Locations | `Locations.json` | `$MatchedLocations` |
| Websites | `Websites.json` | `$MatchedWebsites` |
| Configurations | `Configurations.json` | `$MatchedConfigurations` |
| Contacts | `Contacts.json` | `$MatchedContacts` |
| Layouts | `AssetLayouts.json` | `$MatchedLayouts` |
| LayoutFields | `AssetLayoutsFields.json` | `$AllFields` |
| Assets | `Assets.json` | `$MatchedAssets` |
| AssetPasswords | `AssetPasswords.json` | `$MatchedAssetPasswords` |
| RelationsToCreate | `RelationsToCreate.json` | `$RelationsToCreate` |
| ArticleBase | `ArticleBase.json` | `$MatchedArticles` |
| Articles | `Articles.json` | `$MatchedArticles` |
| Passwords | `Passwords.json` | `$MatchedPasswords` |
| ManualActions | `ManualActions.json` | `$ManualActions` |

Run progress: `MigrationRun.json` (stage → status, times, counts, error). With no `MigrationRun.json`, a stage whose log file exists counts as completed, so migrations started with the old script resume correctly.

## Matching (engine)

Per layout: make sure the identity/date fields exist (append-only field sync), read the layout's assets once, index them by `ITGlue ID`, by the ID at the end of `ITGlue URL`, and by `name|company`.

Per IT Glue item: previous record's Hudu ID → `ITGlue ID` → `ITGlue URL` → exactly one unclaimed name+company match (then IT Glue ID/URL/dates are written onto it) → two or more name matches: manual action, no write → otherwise create.

## Status webhook

Configured in setup (`WebhookUrl`, `WebhookSecret`). HTTPS only. Sent for `run_started`, `phase_started`, `phase_completed`, `run_completed`. Failures to deliver are logged and never stop the migration.

Body (JSON):

```json
{
  "event": "phase_completed",
  "run_id": "6f1c...",
  "migration": "your-company.itglue.com",
  "phase_number": 7,
  "phase_total": 21,
  "phase": "Assets",
  "status": "completed_with_errors",
  "mode": "Full",
  "started_at": "2026-12-04T10:00:00Z",
  "finished_at": "2026-12-04T10:20:00Z",
  "duration_seconds": 1200,
  "counts": { "created": 120, "updated": 0, "matched": 30, "skipped": 2, "failed": 3 },
  "manual_actions_added": 3,
  "error": null,
  "sent_at": "2026-12-04T10:20:01Z"
}
```

Headers:

| Header | Value |
|---|---|
| `X-Migration-Event` | event name |
| `X-Migration-Timestamp` | Unix seconds |
| `X-Migration-Signature` | `sha256=` + hex HMAC-SHA256(secret, `"<timestamp>.<body>"`) |

Receivers verify by recomputing the HMAC over the timestamp, a dot and the raw body, comparing in constant time, and rejecting timestamps older than 5 minutes. The body never contains API keys, passwords or item contents.

## Settings load order

1. Script parameters.
2. Variables already set in the session (settings-file dot-sourcing, the GUI frontend).
3. The settings file (`-SettingsPath`, else the default `%APPDATA%\HuduMigration\settings.json`).
4. Guided setup (first run, `-Setup`, or a missing required value).

Secrets (API keys, webhook secret) are stored with `ConvertFrom-SecureString` and never printed or logged.

## Stages

`. .\ITGlue-Hudu-Migration.ps1 -ListStages` prints the current list. In order:

| # | Stage | Enabled by | Notes |
|---|---|---|---|
| 10 | Companies | always | matches by (de-duplicated) name; creates when `ImportCompanies` |
| 15 | JWTPreload | IT Glue JWT present + folders/checklists | continues on failure |
| 20 | Locations | always | engine; creates when `ImportLocations` |
| 30 | Websites | always | URL + company; creates when `ImportDomains` |
| 40 | Configurations | always | engine; one layout or one per type (`SplitConfigurations`) |
| 50 | Contacts | always | engine |
| 60 | Layouts | `ImportFlexibleAssetLayouts` or `ImportFlexibleAssets` | collision policy; fields appended |
| 70 | Assets | same | pass 1 match/create, pass 2 populate |
| 80 | ArticleStubs | `ImportArticles` | |
| 90 | ArticleContent | `ImportArticles` | Windows only |
| 100 | Passwords | always | name + username matching; creates when `ImportPasswords` |
| 110 | LinkRewrite | always | |
| 200-290 | WrapUpLayouts, Attachments, IPAM, Flags, StandaloneAttachmentArticles, PasswordFolders, Checklists, Relations, Archiving, Vault | per setting | continue on failure |

## Tests

`tests/Migration.*.Tests.ps1` (Pester 5) mock every Hudu / IT Glue call. CI: `.github/workflows/tests.yml` (parse check, PSScriptAnalyzer errors, Pester).
