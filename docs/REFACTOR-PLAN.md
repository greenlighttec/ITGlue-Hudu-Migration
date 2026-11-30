# ITGlue → Hudu Migration: Stage Split, ID Matching, and Incremental Runs

Status: proposal · Branch: `claude/busy-pascal-wmooa9` · Base: fork `main` (`afdb3da`, June 2026)

## 1. Goals

1. Each migration section ("stage") runs on its own: full run, resume, repair, a chosen subset, or an incremental pass.
2. Re-running any stage never creates duplicates. Items are matched by IT Glue ID where the data has it and by name where it does not, and older migrations are upgraded to ID matching as they are touched.
3. Incremental mode updates only items changed in IT Glue since they were last written to Hudu.
4. Merging into a Hudu instance whose layouts already exist works: missing fields are added, existing fields are never removed or retyped.
5. One shared engine does the matching and writing; stages are thin wrappers (CLAUDE.md §1).

## 2. Current state (fork `main`)

### 2.1 Section flow in `ITGlue-Hudu-Migration.ps1`

Companies → Locations → Websites → Configurations → Contacts → Layouts → Assets (base + populate) → Article stubs → Article bodies → Passwords → link rewrite → wrap-up (attachments, IPAM, flags, password folders, checklists, relations, archiving, vault).

Each section either loads its JSON log (only when `$ResumeFound -eq $true` and the file exists) or computes its data and writes the log. Later sections use the **in-memory** variable. Nothing checks memory first and then disk within one run. Only the standalone pieces (`Public/Start-ArticleContent.ps1`, `Get-MissingRelations.ps1:715`) do that.

### 2.2 Matching today

| Type | Matched on | Code |
|---|---|---|
| Companies | name | main script, Companies section |
| Websites | `https://<name>` + company name | Websites section |
| Locations / Configurations / Contacts | name + Hudu company ID | `Private/Import-Items.ps1` |
| Flexible asset layouts | name (with prefix) | Layouts section |
| Flexible assets | **none: always created** | Assets base-asset loop |
| Passwords | **none: always created** | Passwords section |

Duplicate protection for assets and passwords comes only from resume (log file present + `ResumePrevious`).

### 2.3 Split-out files already present

| File | State | Action |
|---|---|---|
| `Public/Start-Companies.ps1`, `Start-Locations`, `Start-Websites`, `Start-Configurations`, `Start-Contacts`, `Start-FlexAssetLayouts` | empty (0 lines) | fill as stage wrappers, or delete |
| `Public/Start-FlexAssets.ps1` | not called; older copy of the populate loop + `…Example` duplicate; contains the `continue`-in-`ForEach-Object` bug | delete (replaced by the stage) |
| `Public/Start-ITGlueToHuduURLRewrite.ps1` | not called; the main script has its own inline copy | delete or make it the single copy |
| `Public/Start-ArticleContent.ps1` | standalone script with its own settings/log loader | convert to stage |
| `Public/Start-ArticleStubs.ps1` | wired in (only real one) | keep |

### 2.4 Hudu fork

`Hudu-Technologies-Inc/ITGlue-Hudu-Migration` `main` (`3422f3f`, 2026-11-25) is 252 commits ahead. It moved pieces to `Public/Jobs/*.ps1`, but those are dot-sourced scripts that read and write the main script's variables. That makes the main file smaller, but the pieces cannot run independently. Our split should keep stage boundaries aligned with their section headers so fixes can be ported section by section.

## 3. Field history (what a past migration left in Hudu)

From git history (fork `main`, upstream `2024-dev`, `2025-dev`):

| Field | Flexible-asset layouts since | Locations / Configs / Contacts |
|---|---|---|
| `Imported from ITGlue` | 2021-06-17 (`13464dc`) | never |
| `ITGlue URL`, `ITGlue ID` | 2023-08-01 (`8558996`) | `ITGlue ID` only since 2026-03-05 (`81be6e2`) and only when `IncludeITGlueID` is on; ignored on command-line runs because `$settings` is null |
| `ITG Date Created`, `ITG Date Last Updated` | 2026-03-19 (`0b18f3b`) | since 2026-03-19 |

Matching must work out per layout which identity fields exist; it cannot assume them.

## 4. Design

### 4.1 Stage contract

Each stage is a function:

```powershell
function Invoke-MigrationStage<Name> {
    param(
        [hashtable]$State,          # shared state object (see 4.2)
        [ValidateSet('Full','Incremental','RepairOnly')]$Mode = 'Full'
    )
    # 1. Get-MigrationState -Name <inputs> -State $State   (memory → disk → clear error)
    # 2. match / create / update through the engine (4.4)
    # 3. Save-MigrationState -Name <output> -Value ... -State $State   (always, even if empty)
    # 4. return a result object: Created, Updated, Skipped, Matched, Failed counts + failures
}
```

Plus a standalone wrapper per stage (`Public/Stages/<Name>.ps1`) that initializes settings/modules once and calls the function. Running the wrapper on its own = resume / repair / selective run.

`ITGlue-Hudu-Migration.ps1` becomes: init → pre-flight → `foreach ($stage in $Stages) { Invoke-MigrationStage... }` → summary. A `$Stages` setting (default: all) picks a subset.

### 4.2 State: memory first, then disk

- `Get-MigrationState -Name Companies`: returns the in-memory value if set, else loads `MigrationLogs\Companies.json`, else throws `Stage 'Locations' needs Companies; run Companies first`.
- `Save-MigrationState`: writes the log **every time** (an empty array when the stage is disabled), so a later stage never finds a missing file.
- Lookup tables are rebuilt from logged data, never kept as separate hidden state:
  - `ITGCompaniesHashTable` ← `Companies.json`
  - `ScopedCompanyIds` ← `Companies.json` ITGIDs (fixes resume breaking Locations/Configs/Contacts and every scoped filter)
  - `ITGLocations` ← re-fetched, or stored in `Locations.json`
- `ManualActions` is append-only (`ManualActions.jsonl`, one line per entry), merged into the HTML report at the end. Today four sections overwrite `ManualActions.json`.
- Every object read back from disk goes through one normalizer that turns `HuduLayoutField` and similar back into hashtables and lists back into ArrayLists. After `ConvertFrom-Json` they are plain objects, which breaks `.Add()`, `.Clone()` and hashtable indexing.

### 4.3 Layout field sync (done: `Public/Sync-HuduLayoutFields.ps1`)

- Append-only: re-sends existing fields with their IDs, adds missing ones at the requested position if free, otherwise at highest position + 1; never marks added fields required; checks the live layout afterwards (`Invoke-HuduRequest` returns `$null` instead of throwing).
- Runs on pre-existing layouts in the Layouts stage and before base-asset creation; an in-loop guard before each `Set-HuduAsset` adds anything still missing and drops what can't be added.
- To do: call it for the Locations/Configurations/Contacts layouts too (identity + date fields), so older migrations gain ID fields.

### 4.4 Engine: expanded `Import-Items` → `Sync-MigrationItems`

One function for every asset-backed type (Locations, Configurations, Contacts, flexible assets), then extended to Companies, Websites, Passwords with type-specific adapters.

Inputs: IT Glue items, target Hudu layout, field-map script block, mode.

Per layout:
1. Ensure identity/date fields exist (4.3).
2. `Get-HuduAssets -assetlayoutid` once; build indexes:
   - `ById`: `ITGlue ID` value → asset
   - `ByUrlId`: ID parsed from the end of `ITGlue URL` → asset
   - `ByNameCompany`: `name|company_id` → list of assets

Per IT Glue item:
1. `ById` hit → match.
2. else `ByUrlId` hit → match.
3. else `ByNameCompany` has **exactly one** candidate whose `ITGlue ID` is empty → match and **backfill** `ITGlue ID`, `ITGlue URL` and the dates.
4. else two or more candidates → manual action (`Ambiguous name match`), no write.
5. else → create.

Write step:
- Create → create, then populate (two passes for flexible assets so tags can resolve).
- Match + `Full` → update.
- Match + `Incremental` → update only when changed (4.5).
- `RepairOnly` → only items listed in `FailedAssetWrites.json` / marked `Update-Failed`.

Every write: reset result variables per item, try/catch, record failures in `FailedAssetWrites.json` + manual actions (already done for assets).

### 4.5 Incremental change detection

| Hudu field present | Changed when |
|---|---|
| `ITG Date Last Updated` | IT Glue `updated-at` > field value |
| only `Imported from ITGlue` (flexible assets 2021 – Mar 2026) | IT Glue `updated-at` > field value (populate time, which is what "changed since last write" needs) |
| neither (old Locations/Configs/Contacts) | compare mapped field values; update on difference |

Every write sets both `ITG Date Last Updated` and `Imported from ITGlue`.

### 4.6 Stage list and dependencies

| Stage | Needs | Writes |
|---|---|---|
| Companies | — | `Companies.json` |
| Locations | Companies | `Locations.json` |
| Websites | Companies | `Websites.json` |
| Configurations | Companies, Locations | `Configurations.json` |
| Contacts | Companies, Locations | `Contacts.json` |
| Layouts | Configurations, Contacts, Locations (tag targets) | `AssetLayouts.json`, `AssetLayoutsFields.json` |
| Assets | Layouts, Companies, Contacts, Configurations, Locations, Websites | `Assets.json`, `AssetPasswords.json`, `RelationsToCreate.json`, `FailedAssetWrites.json` |
| ArticleStubs | Companies | `ArticleBase.json` |
| ArticleContent | ArticleStubs | `Articles.json` |
| Passwords | Companies, Websites, Assets | `Passwords.json` |
| LinkRewrite | Articles, Assets, Passwords, Companies | `Replaced*URL.json` |
| WrapUp-* | as today | as today |

## 5. Work order

1. **Clean up**: delete `Start-FlexAssets.ps1` (+ `…Example`), the unused `Start-ITGlueToHuduURLRewrite.ps1` (or make it the only copy), and the empty `Start-*.ps1` stubs.
2. **State helpers**: `Get-MigrationState`, `Save-MigrationState`, the normalizer, append-only manual actions. Retrofit into the current main script without moving code yet. This alone fixes the resume bugs.
3. **Assets stage**: first conversion, as the test case for the pattern; uses the engine with ID → URL → name matching and backfill.
4. **Companies + Locations stages**: everything else depends on their IT Glue ID → Hudu ID mapping.
5. **Configurations, Contacts, Websites, Passwords**: Passwords gets matching for the first time (name + company + username, then backfill).
6. **Articles, LinkRewrite, WrapUp**.
7. **Incremental mode** across all stages.

## 6. Known defects to fix along the way

From the line-by-line review of fork `main`. "Hudu" = status in the Hudu fork's `main`.

| # | Defect | Location (fork main) | Hudu | Stage |
|---|---|---|---|---|
| 1 | `continue` in `ForEach-Object` skipped whole asset population | Assets populate | fixed | **fixed on this branch** |
| — | stale `$UpdatedHuduAsset` carried previous asset's object | Assets populate | fixed | **fixed on this branch** |
| — | missing layout fields made create/update fail | Layouts/Assets | not addressed | **fixed on this branch** |
| 2 | resume skips building `ITGCompaniesHashTable`, `ScopedCompanyIds`, `ITGLocations` | Companies section | not checked | step 2 |
| 3 | archive decision uses leftover `$itgimport` | `Private/Import-Items.ps1:121` | fixed | step 3 |
| 4 | domain passwords created with `passwordable_type = 'Asset'` and a website ID | Passwords | fixed (company scope + relation) | step 5 |
| 5 | asset link rewrite only touches `itglue_url/id/imported` fields (inverted) | LinkRewrite | present | step 6 |
| 6 | asset-password link rewrite uses the asset ID as a password ID | LinkRewrite | present | step 6 |
| 7 | image `<a>` link filter never references `$_` | Article bodies | present | step 6 |
| 8 | `$fullImgUrl` not reset for ITG-URL images (wrong image uploaded) | Article bodies | not checked | step 6 |
| 9 | layout-by-layout option passes `2` to `Confirm-Import`, which only handles `S` | Layouts | present | step 3 |
| 10 | required-field lookup uses `name` instead of `name-key`; `-gt 1` should be `-gt 0` | Layouts | present | step 3 |
| 11 | `$settings` null on command-line runs: `IncludeITGlueID`, `SplitConfigurations` ignored; `Join-Path $settings.MigrationLogs` fails | several | present | step 2 |
| 12 | company type dropped when no primary location | Companies | fixed | step 4 |
| 13 | OTP secret printed to console in invalid-OTP warning | Passwords | present | step 5 |
| 14 | wrap-up activates every Hudu layout and re-enables monitoring on pre-existing websites | WrapUp | not checked | step 6 |

## 7. Testing

- Pester tests per engine function and per matcher rule (ID / URL / single name / ambiguous / create), with recorded Hudu responses as fixtures. The Hudu fork already has a `tests/` folder with Pester tests that can be borrowed.
- A scratch Hudu instance with seeded layouts covering each field-history case in §3 (pre-2023, 2023–2026, current) to check backfill and incremental behaviour.
- CI: run Pester + PSScriptAnalyzer on push (CLAUDE.md §3; the repo has no CI today).

## 8. Docs (CLAUDE.md §5)

- Feature/configuration guide: every setting (`$Stages`, `Mode`, `IncludeITGlueID`, `SplitConfigurations`, prefixes, resume) with purpose, where it's set, options, defaults.
- Security controls: a short matrix for what applies to a client-side tool — secret handling (API keys via SecureString/DPAPI, no secrets in logs/console), log contents, TLS. The DB/RLS/auth sections of CLAUDE.md do not apply to this tool.
