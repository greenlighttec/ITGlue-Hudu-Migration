# Migration runtime core: context, state, manual actions, stage registry, stage runner, run manifest.
# Dot-sourced by ITGlue-Hudu-Migration.ps1. See docs/ARCHITECTURE.md.

#region State registry
# State name -> JSON log file + the session variable the existing helper scripts read.
$global:MigrationStateMap = [ordered]@{
    Companies         = @{ File = 'Companies.json';          Variable = 'MatchedCompanies' }
    Locations         = @{ File = 'Locations.json';          Variable = 'MatchedLocations' }
    Websites          = @{ File = 'Websites.json';           Variable = 'MatchedWebsites' }
    Configurations    = @{ File = 'Configurations.json';     Variable = 'MatchedConfigurations' }
    Contacts          = @{ File = 'Contacts.json';           Variable = 'MatchedContacts' }
    Layouts           = @{ File = 'AssetLayouts.json';       Variable = 'MatchedLayouts' }
    LayoutFields      = @{ File = 'AssetLayoutsFields.json'; Variable = 'AllFields' }
    Assets            = @{ File = 'Assets.json';             Variable = 'MatchedAssets' }
    AssetPasswords    = @{ File = 'AssetPasswords.json';     Variable = 'MatchedAssetPasswords' }
    RelationsToCreate = @{ File = 'RelationsToCreate.json';  Variable = 'RelationsToCreate' }
    ArticleBase       = @{ File = 'ArticleBase.json';        Variable = 'MatchedArticles' }
    Articles          = @{ File = 'Articles.json';           Variable = 'MatchedArticles' }
    Passwords         = @{ File = 'Passwords.json';          Variable = 'MatchedPasswords' }
    ManualActions     = @{ File = 'ManualActions.json';      Variable = 'ManualActions' }
    FailedAssetWrites = @{ File = 'FailedAssetWrites.json';  Variable = 'FailedAssetWrites' }
}
#endregion

#region Context
function New-MigrationContext {
    param(
        [Parameter(Mandatory)][string]$LogsPath,
        [ValidateSet('Full', 'Repair', 'Incremental')][string]$Mode = 'Full',
        [string[]]$ITGIds = @(),
        [string[]]$CompanyITGIds = @(),
        [hashtable]$Settings = @{},
        [bool]$Resume = $true
    )
    if (-not (Test-Path -LiteralPath $LogsPath)) { $null = New-Item -ItemType Directory -Path $LogsPath -Force }
    $ctx = [pscustomobject]@{
        RunId         = [guid]::NewGuid().Guid
        StartedAt     = (Get-Date).ToUniversalTime()
        LogsPath      = $LogsPath
        Mode          = $Mode
        Filter        = [pscustomobject]@{ ITGIds = @($ITGIds | Where-Object { $_ } | ForEach-Object { "$_" }); CompanyITGIds = @($CompanyITGIds | Where-Object { $_ } | ForEach-Object { "$_" }) }
        Settings      = $Settings
        Resume        = $Resume
        Results       = [System.Collections.ArrayList]@()
        ManifestPath  = Join-Path $LogsPath 'MigrationRun.json'
    }
    $global:HuduMigrationContext = $ctx
    return $ctx
}

function Get-MigrationContext {
    if (-not $global:HuduMigrationContext) { throw "No migration context. Start the script first: . .\ITGlue-Hudu-Migration.ps1" }
    return $global:HuduMigrationContext
}

function Test-MigrationFilterActive {
    param([Parameter(Mandatory)]$Context)
    return ($Context.Filter.ITGIds.Count -gt 0 -or $Context.Filter.CompanyITGIds.Count -gt 0)
}

function Select-MigrationItems {
    # Applies -ITGIds / -CompanyITGIds to a list of IT Glue API objects (id, attributes.organization-id).
    param(
        [Parameter(Mandatory)]$Context,
        [AllowNull()][array]$Items,
        [scriptblock]$CompanyIdOf = { $args[0].attributes.'organization-id' },
        [switch]$IsCompany
    )
    $out = @($Items | Where-Object { $_ })
    if ($Context.Filter.ITGIds.Count -gt 0) {
        $out = @($out | Where-Object { "$($_.id)" -in $Context.Filter.ITGIds })
    }
    if ($Context.Filter.CompanyITGIds.Count -gt 0) {
        if ($IsCompany) { $out = @($out | Where-Object { "$($_.id)" -in $Context.Filter.CompanyITGIds }) }
        else { $out = @($out | Where-Object { "$(& $CompanyIdOf $_)" -in $Context.Filter.CompanyITGIds }) }
    }
    return ,$out
}
#endregion

#region State
function ConvertTo-MigrationList {
    # JSON round trips turn ArrayLists into fixed arrays and single items into scalars; always hand back an ArrayList.
    param([AllowNull()]$Value)
    $list = [System.Collections.ArrayList]@()
    foreach ($v in @($Value)) { if ($null -ne $v) { $null = $list.Add($v) } }
    return ,$list
}

function Get-MigrationStatePath {
    param([Parameter(Mandatory)][string]$Name, $Context = (Get-MigrationContext))
    $entry = $global:MigrationStateMap[$Name]
    if (-not $entry) { throw "Unknown migration state '$Name'." }
    return (Join-Path $Context.LogsPath $entry.File)
}

function Get-MigrationState {
    <#
    In-memory value first (the session variable), then the JSON log, else an empty list.
    -Required throws when neither exists, naming the stage that produces it.
    -Reload ignores the session variable and reads the file.
    #>
    param(
        [Parameter(Mandatory)][string]$Name,
        [switch]$Required,
        [switch]$Reload,
        $Context = (Get-MigrationContext)
    )
    $entry = $global:MigrationStateMap[$Name]
    if (-not $entry) { throw "Unknown migration state '$Name'." }
    $current = Get-Variable -Name $entry.Variable -Scope Global -ValueOnly -ErrorAction SilentlyContinue
    if (-not $Reload -and $null -ne $current -and @($current).Count -gt 0) {
        $list = ConvertTo-MigrationList $current
        Set-Variable -Name $entry.Variable -Scope Global -Value $list
        return ,$list
    }
    $path = Get-MigrationStatePath -Name $Name -Context $Context
    if (Test-Path -LiteralPath $path) {
        $raw = Get-Content -LiteralPath $path -Raw -ErrorAction Stop
        $parsed = if ([string]::IsNullOrWhiteSpace($raw)) { @() } else { $raw | ConvertFrom-Json -Depth 100 }
        $list = ConvertTo-MigrationList $parsed
        Set-Variable -Name $entry.Variable -Scope Global -Value $list
        return ,$list
    }
    if ($Required) {
        $producer = (Get-MigrationStageRegistry | Where-Object { $Name -in $_.Produces } | Select-Object -First 1).Name
        throw "Required migration state '$Name' was not found in memory or at $path. Run the $($producer ?? $Name) stage first."
    }
    $empty = [System.Collections.ArrayList]@()
    Set-Variable -Name $entry.Variable -Scope Global -Value $empty
    return ,$empty
}

function Save-MigrationState {
    # Always writes the log (empty array included) and refreshes the session variable.
    param(
        [Parameter(Mandatory)][string]$Name,
        [AllowNull()]$Value,
        [int]$Depth = 100,
        $Context = (Get-MigrationContext)
    )
    $entry = $global:MigrationStateMap[$Name]
    if (-not $entry) { throw "Unknown migration state '$Name'." }
    $list = ConvertTo-MigrationList $Value
    Set-Variable -Name $entry.Variable -Scope Global -Value $list
    $path = Get-MigrationStatePath -Name $Name -Context $Context
    $tmp = "$path.tmp"
    $json = if ($list.Count -eq 0) { '[]' } else { ConvertTo-Json -InputObject @($list) -Depth $Depth }
    Set-Content -LiteralPath $tmp -Value $json -Encoding utf8
    Move-Item -LiteralPath $tmp -Destination $path -Force
}

function Merge-MigrationRecords {
    # Replaces records with the same ITGID and appends new ones; keeps everything else (filtered runs).
    param([AllowNull()][array]$Existing, [AllowNull()][array]$Updates)
    $byId = [ordered]@{}
    foreach ($r in @($Existing | Where-Object { $_ })) { $byId["$($r.ITGID)"] = $r }
    foreach ($u in @($Updates | Where-Object { $_ })) { $byId["$($u.ITGID)"] = $u }
    return ,(ConvertTo-MigrationList @($byId.Values))
}
#endregion

#region Manual actions and results
function Add-MigrationManualAction {
    param(
        [Parameter(Mandatory)][string]$Type,
        [string]$Name,
        [string]$Company,
        $HuduID,
        [string]$Field,
        [string]$Notes,
        [string]$Action,
        [string]$Data,
        [string]$HuduUrl,
        [string]$ITGUrl,
        $Result
    )
    $list = Get-Variable -Name ManualActions -Scope Global -ValueOnly -ErrorAction SilentlyContinue
    if ($null -eq $list -or $list.IsFixedSize) {
        $list = ConvertTo-MigrationList $list
        Set-Variable -Name ManualActions -Scope Global -Value $list
    }
    $null = $list.Add([pscustomobject]@{
        Document_Name = $Name
        Type          = $Type
        Company_Name  = $Company
        HuduID        = $HuduID
        Field_Name    = $Field
        Notes         = $Notes
        Action        = $Action
        Data          = $Data
        Hudu_URL      = $HuduUrl
        ITG_URL       = $ITGUrl
    })
    if ($Result) { $Result.ManualActions++ }
}

function New-StageResult {
    param([Parameter(Mandatory)][string]$Name)
    [pscustomobject]@{
        Name          = $Name
        Status        = 'running'
        Created       = 0
        Updated       = 0
        Matched       = 0
        Skipped       = 0
        Failed        = 0
        ManualActions = 0
        Error         = $null
        StartedAt     = (Get-Date).ToUniversalTime()
        FinishedAt    = $null
        Notes         = [System.Collections.ArrayList]@()
    }
}

function Add-StageCount {
    param([Parameter(Mandatory)]$Result, [ValidateSet('Created', 'Updated', 'Matched', 'Skipped', 'Failed')][string]$Kind, [int]$By = 1)
    $Result.$Kind += $By
}
#endregion

#region Stage registry
$global:MigrationStageRegistry = $global:MigrationStageRegistry ?? [System.Collections.ArrayList]@()

function Register-MigrationStage {
    param(
        [Parameter(Mandatory)][int]$Number,
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$Function,
        [string[]]$Requires = @(),
        [string[]]$Produces = @(),
        # Setting name that must be $true for the stage to run (empty: always runs).
        [string]$EnabledSetting,
        # Extra condition, evaluated with the context as $args[0].
        [scriptblock]$EnabledWhen,
        [switch]$ContinueOnFailure,
        [string]$Description
    )
    $existing = $global:MigrationStageRegistry | Where-Object { $_.Name -eq $Name }
    if ($existing) { $null = $global:MigrationStageRegistry.Remove($existing) }
    $null = $global:MigrationStageRegistry.Add([pscustomobject]@{
        Number = $Number; Name = $Name; Function = $Function; Requires = $Requires; Produces = $Produces
        EnabledSetting = $EnabledSetting; EnabledWhen = $EnabledWhen; ContinueOnFailure = [bool]$ContinueOnFailure; Description = $Description
    })
}

function Get-MigrationStageRegistry {
    return @($global:MigrationStageRegistry | Sort-Object Number)
}

function Test-MigrationStageEnabled {
    param([Parameter(Mandatory)]$Stage, [Parameter(Mandatory)]$Context)
    if ($Stage.EnabledSetting) {
        $v = $Context.Settings[$Stage.EnabledSetting]
        if ($true -ne $v -and "$v" -notin @('True', 'true', '1', 'yes', 'y')) { return $false }
    }
    if ($Stage.EnabledWhen) { return [bool](& $Stage.EnabledWhen $Context) }
    return $true
}
#endregion

#region Run manifest
function Get-MigrationManifest {
    param($Context = (Get-MigrationContext))
    if (Test-Path -LiteralPath $Context.ManifestPath) {
        try { return (Get-Content -LiteralPath $Context.ManifestPath -Raw | ConvertFrom-Json -AsHashtable -Depth 20) } catch { }
    }
    return @{ stages = @{} }
}

function Set-MigrationManifestStage {
    param([Parameter(Mandatory)]$Result, $Context = (Get-MigrationContext))
    $manifest = Get-MigrationManifest -Context $Context
    if (-not $manifest.stages) { $manifest.stages = @{} }
    $manifest.last_run_id = $Context.RunId
    $manifest.stages[$Result.Name] = @{
        status      = $Result.Status
        run_id      = $Context.RunId
        mode        = $Context.Mode
        filtered    = (Test-MigrationFilterActive -Context $Context)
        started_at  = $Result.StartedAt.ToString('o')
        finished_at = $Result.FinishedAt.ToString('o')
        counts      = @{ created = $Result.Created; updated = $Result.Updated; matched = $Result.Matched; skipped = $Result.Skipped; failed = $Result.Failed }
        error       = $Result.Error
    }
    $manifest | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $Context.ManifestPath -Encoding utf8
}

function Test-MigrationStageCompleted {
    # Completed in an earlier unfiltered run. Without a manifest entry, a stage whose log exists counts as completed
    # (migrations started by the previous script).
    param([Parameter(Mandatory)]$Stage, $Context = (Get-MigrationContext))
    $manifest = Get-MigrationManifest -Context $Context
    $entry = $manifest.stages[$Stage.Name]
    if ($entry) { return ($entry.status -in @('completed', 'completed_with_errors') -and -not $entry.filtered -and $entry.mode -ne 'Repair') }
    # The log-file fallback is only for migrations the previous script started (no stage in the manifest yet).
    # Once this runtime has recorded any stage, a log file can come from an earlier stage (ArticleStubs writes
    # Articles.json, which ArticleContent produces) and must not mark a stage that never ran as completed.
    if ($manifest.stages -and $manifest.stages.Count -gt 0) { return $false }
    foreach ($p in $Stage.Produces) {
        $path = Get-MigrationStatePath -Name $p -Context $Context
        if (Test-Path -LiteralPath $path) { return $true }
    }
    return $false
}
#endregion

#region Runner
function Invoke-MigrationStage {
    <#
    Runs one registered stage: webhook start/finish, job timeline, result status, manifest, manual actions saved.
    Returns the stage result.
    #>
    param(
        [Parameter(Mandatory)][string]$Name,
        [ValidateSet('Full', 'Repair', 'Incremental')][string]$Mode,
        [string[]]$ITGIds,
        [string[]]$CompanyITGIds,
        [int]$PhaseNumber = 0,
        [int]$PhaseTotal = 0
    )
    $ctx = Get-MigrationContext
    if ($PSBoundParameters.ContainsKey('Mode')) { $ctx.Mode = $Mode }
    if ($PSBoundParameters.ContainsKey('ITGIds')) { $ctx.Filter.ITGIds = @($ITGIds | ForEach-Object { "$_" }) }
    if ($PSBoundParameters.ContainsKey('CompanyITGIds')) { $ctx.Filter.CompanyITGIds = @($CompanyITGIds | ForEach-Object { "$_" }) }
    if ($ctx.Mode -eq 'Incremental') { throw "Incremental mode is not implemented yet. Use Full or Repair." }

    $stage = Get-MigrationStageRegistry | Where-Object { $_.Name -eq $Name } | Select-Object -First 1
    if (-not $stage) { throw "Unknown stage '$Name'. Stages: $((Get-MigrationStageRegistry).Name -join ', ')" }
    if (-not (Get-Command -Name $stage.Function -ErrorAction SilentlyContinue)) { throw "Stage '$Name' function $($stage.Function) is not loaded." }

    $result = New-StageResult -Name $stage.Name
    $null = Get-MigrationState -Name ManualActions   # load existing entries before anything appends
    $manualBefore = @($global:ManualActions).Count

    Write-Host ""
    Write-Host "==== [$PhaseNumber/$PhaseTotal] $($stage.Name) ($($ctx.Mode)$(if (Test-MigrationFilterActive -Context $ctx) { ', filtered' })) ====" -ForegroundColor Cyan
    Send-MigrationStatus -Event 'phase_started' -Context $ctx -PhaseName $stage.Name -PhaseNumber $PhaseNumber -PhaseTotal $PhaseTotal -Result $result
    if (Get-Command -Name Start-MigrationJob -ErrorAction SilentlyContinue) { $null = Start-MigrationJob -Name $stage.Name }

    try {
        $returned = & $stage.Function -Context $ctx -Result $result
        if ($returned -and $returned -ne $result -and $returned.PSObject.Properties['Status']) { $result = $returned }
        $result.Status = if ($result.Failed -gt 0) { 'completed_with_errors' } else { 'completed' }
    } catch {
        $result.Status = 'failed'
        $result.Error = "$($_.Exception.Message)"
        Write-Host "Stage $($stage.Name) failed: $($result.Error)" -ForegroundColor Red
        Write-Host ($_.ScriptStackTrace) -ForegroundColor DarkGray
    }
    $result.FinishedAt = (Get-Date).ToUniversalTime()
    $result.ManualActions = [math]::Max($result.ManualActions, @($global:ManualActions).Count - $manualBefore)

    try { Save-MigrationState -Name ManualActions -Value $global:ManualActions -Context $ctx } catch { Write-Warning "Could not save ManualActions.json: $($_.Exception.Message)" }
    if (Get-Command -Name Complete-MigrationJob -ErrorAction SilentlyContinue) { $null = Complete-MigrationJob -Name $stage.Name -CompletedAt (Get-Date) }
    Set-MigrationManifestStage -Result $result -Context $ctx
    $null = $ctx.Results.Add($result)

    $color = switch ($result.Status) { 'completed' { 'Green' } 'completed_with_errors' { 'Yellow' } default { 'Red' } }
    Write-Host ("{0}: {1} (created {2}, updated {3}, matched {4}, skipped {5}, failed {6}, manual actions {7})" -f $stage.Name, $result.Status, $result.Created, $result.Updated, $result.Matched, $result.Skipped, $result.Failed, $result.ManualActions) -ForegroundColor $color
    Send-MigrationStatus -Event 'phase_completed' -Context $ctx -PhaseName $stage.Name -PhaseNumber $PhaseNumber -PhaseTotal $PhaseTotal -Result $result
    return $result
}

function Invoke-Migration {
    <#
    Runs stages in order. -Stages: exactly those (in registry order), even if completed before.
    Otherwise: every enabled stage, skipping ones completed earlier when resuming.
    Stops after a failed stage unless that stage is ContinueOnFailure.
    #>
    param([string[]]$Stages)
    $ctx = Get-MigrationContext
    $registry = Get-MigrationStageRegistry
    $explicit = @($Stages | Where-Object { $_ })
    foreach ($s in $explicit) { if ($s -notin $registry.Name) { throw "Unknown stage '$s'. Stages: $($registry.Name -join ', ')" } }
    $plan = if ($explicit.Count) { @($registry | Where-Object { $_.Name -in $explicit }) } else { @($registry | Where-Object { Test-MigrationStageEnabled -Stage $_ -Context $ctx }) }
    $total = $plan.Count

    Send-MigrationStatus -Event 'run_started' -Context $ctx -PhaseTotal $total
    $runStatus = 'completed'
    $n = 0
    foreach ($stage in $plan) {
        $n++
        if (-not $explicit.Count -and $ctx.Resume -and (Test-MigrationStageCompleted -Stage $stage -Context $ctx)) {
            Write-Host "[$n/$total] $($stage.Name): already completed in this migration, skipping." -ForegroundColor DarkGray
            $skip = New-StageResult -Name $stage.Name; $skip.Status = 'skipped'; $skip.FinishedAt = (Get-Date).ToUniversalTime()
            $null = $ctx.Results.Add($skip)
            Send-MigrationStatus -Event 'phase_completed' -Context $ctx -PhaseName $stage.Name -PhaseNumber $n -PhaseTotal $total -Result $skip
            continue
        }
        $r = Invoke-MigrationStage -Name $stage.Name -PhaseNumber $n -PhaseTotal $total
        if ($r.Status -eq 'completed_with_errors' -and $runStatus -eq 'completed') { $runStatus = 'completed_with_errors' }
        if ($r.Status -eq 'failed') {
            $runStatus = 'failed'
            if (-not $stage.ContinueOnFailure) {
                Write-Host "Stopping: stage $($stage.Name) failed. Fix the cause and re-run; completed stages are skipped automatically." -ForegroundColor Red
                break
            }
        }
    }
    Send-MigrationStatus -Event 'run_completed' -Context $ctx -PhaseTotal $total -RunStatus $runStatus
    return $runStatus
}
#endregion

#region Small shared helpers
function Get-ITGCompanyLookup {
    # IT Glue org id -> company record, from the Companies state (works after a resume).
    $map = @{}
    foreach ($c in (Get-MigrationState -Name Companies)) { if ($c) { $map["$($c.ITGID)"] = $c } }
    return $map
}

function Get-HuduIdFromRecord {
    param($Record)
    if ($null -eq $Record) { return $null }
    $id = "$($Record.HuduID)"
    if ($id -match '^\d+$' -and [int64]$id -gt 0) { return [int]$id }
    return $null
}
#endregion
