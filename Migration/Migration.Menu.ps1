# Interactive menu: the one way to drive the migration. Everything is chosen here or in setup; there are no
# command-line switches beyond -Unattended (scheduled runs).

$global:MigrationFailedStatuses = @('Create-Failed', 'Update-Failed', 'Preparation-Failed', 'Content-Failed', 'Content-Images-Failed', 'First Pass', 'Ambiguous', 'Asset-Field-Not-Migrated')

#region Prompt helpers
function Read-MenuNumber {
    param([Parameter(Mandatory)][string]$Prompt, [Parameter(Mandatory)][int]$Max, [int]$Min = 0)
    while ($true) {
        $a = Read-Host $Prompt
        if ($a -match '^\d+$' -and [int]$a -ge $Min -and [int]$a -le $Max) { return [int]$a }
        Write-Host "  Enter a number from $Min to $Max." -ForegroundColor Yellow
    }
}

function Read-YesNo {
    param([Parameter(Mandatory)][string]$Prompt, [bool]$Default = $false)
    $a = Read-Host "$Prompt [$(if ($Default) { 'Y/n' } else { 'y/N' })]"
    if ([string]::IsNullOrWhiteSpace($a)) { return $Default }
    return ($a -match '^(y|yes)$')
}
#endregion

#region Status
function Get-StageFailureCount {
    # Items recorded as failed/unfinished for a stage (what Repair would retry).
    param([Parameter(Mandatory)]$Stage)
    $n = 0
    foreach ($s in $Stage.Produces) {
        if ($s -notin @('Companies', 'Locations', 'Websites', 'Configurations', 'Contacts', 'Layouts', 'Assets', 'ArticleBase', 'Articles', 'Passwords')) { continue }
        $path = Get-MigrationStatePath -Name $s
        if (-not (Test-Path -LiteralPath $path)) { continue }
        $n += @((Get-MigrationState -Name $s) | Where-Object { "$($_.Imported)" -in $global:MigrationFailedStatuses }).Count
    }
    return $n
}

function Show-MigrationStatus {
    $ctx = Get-MigrationContext
    $manifest = Get-MigrationManifest -Context $ctx
    Write-Host ""
    Write-Host ("{0,-4} {1,-28} {2,-22} {3,-17} {4,8} {5,8} {6,8}" -f '#', 'Stage', 'Status', 'Last run', 'Created', 'Failed', 'To fix') -ForegroundColor Cyan
    $i = 0
    foreach ($stage in Get-MigrationStageRegistry) {
        $i++
        $entry = $manifest.stages[$stage.Name]
        $enabled = Test-MigrationStageEnabled -Stage $stage -Context $ctx
        $status = if ($entry) { $entry.status } elseif (Test-MigrationStageCompleted -Stage $stage -Context $ctx) { 'completed (earlier)' } elseif ($enabled) { 'not run' } else { 'off in settings' }
        $last = if ($entry.finished_at) { ([datetime]$entry.finished_at).ToLocalTime().ToString('yyyy-MM-dd HH:mm') } else { '' }
        $fix = Get-StageFailureCount -Stage $stage
        $color = switch -Wildcard ($status) { 'completed*' { if ($fix -gt 0) { 'Yellow' } else { 'Green' } } 'failed' { 'Red' } 'off in settings' { 'DarkGray' } default { 'White' } }
        Write-Host ("{0,-4} {1,-28} {2,-22} {3,-17} {4,8} {5,8} {6,8}" -f $i, $stage.Name, $status, $last, $entry.counts.created, $entry.counts.failed, $(if ($fix) { $fix } else { '' })) -ForegroundColor $color
    }
    $manual = @(Get-MigrationState -Name ManualActions).Count
    Write-Host "Manual actions recorded: $manual   Logs: $($ctx.LogsPath)" -ForegroundColor DarkGray
}
#endregion

#region Run choices
function Select-MigrationStagesFromMenu {
    $registry = Get-MigrationStageRegistry
    $i = 0
    foreach ($s in $registry) { $i++; Write-Host ("  {0,2}) {1,-28} {2}" -f $i, $s.Name, $s.Description) }
    while ($true) {
        $a = Read-Host "Stages to run (numbers or names, comma separated; blank = cancel)"
        if ([string]::IsNullOrWhiteSpace($a)) { return @() }
        $picked = foreach ($part in ($a -split '[,\s]+' | Where-Object { $_ })) {
            if ($part -match '^\d+$' -and [int]$part -ge 1 -and [int]$part -le $registry.Count) { $registry[[int]$part - 1].Name }
            else { ($registry | Where-Object { $_.Name -ieq $part }).Name }
        }
        $picked = @($picked | Where-Object { $_ } | Select-Object -Unique)
        if ($picked.Count) { return $picked }
        Write-Host "  Nothing matched; try again." -ForegroundColor Yellow
    }
}

function Read-MigrationFilter {
    # Optional limits for a run: companies (by name or IT Glue org ID) and specific IT Glue item IDs.
    $filter = [pscustomobject]@{ CompanyITGIds = @(); ITGIds = @() }
    if (-not (Read-YesNo -Prompt 'Limit this run to some companies or items?' -Default $false)) { return $filter }
    $companies = Get-MigrationState -Name Companies
    $a = Read-Host "Companies (names or IT Glue organization IDs, comma separated; blank = all)"
    foreach ($part in ($a -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })) {
        if ($part -match '^\d+$') { $filter.CompanyITGIds += $part; continue }
        $hits = @($companies | Where-Object { "$($_.CompanyName)" -like "*$part*" -or "$($_.ITGCompanyObject.attributes.name)" -like "*$part*" })
        if ($hits.Count -eq 0) { Write-Host "  No company matches '$part' (run Companies first if it is new)." -ForegroundColor Yellow }
        else { Write-Host "  '$part' -> $(($hits.CompanyName) -join ', ')" -ForegroundColor DarkGray; $filter.CompanyITGIds += @($hits.ITGID | ForEach-Object { "$_" }) }
    }
    $ids = Read-Host "Specific IT Glue item IDs in those stages (comma separated; blank = all)"
    $filter.ITGIds = @($ids -split '[,\s]+' | Where-Object { $_ -match '^\d+$' })
    $filter.CompanyITGIds = @($filter.CompanyITGIds | Select-Object -Unique)
    return $filter
}

function Set-MigrationRunOptions {
    param([string]$Mode = 'Full', [string[]]$ITGIds = @(), [string[]]$CompanyITGIds = @(), [bool]$Resume = $true)
    $ctx = Get-MigrationContext
    $ctx.Mode = $Mode
    $ctx.Filter.ITGIds = @($ITGIds | ForEach-Object { "$_" })
    $ctx.Filter.CompanyITGIds = @($CompanyITGIds | ForEach-Object { "$_" })
    $ctx.Resume = $Resume
    $ctx.RunId = [guid]::NewGuid().Guid
    $ctx.StartedAt = (Get-Date).ToUniversalTime()
    $ctx.Results.Clear()
}
#endregion

#region Menu
function Show-MigrationMenu {
    <#
    Loop: status, then choose. Runs go through Invoke-Migration (webhooks, manifest, summary). Settings changes reload
    the session. Exit leaves functions and state loaded in the PowerShell session.
    #>
    param([Parameter(Mandatory)][scriptblock]$OnSettingsChanged, [Parameter(Mandatory)][scriptblock]$BeforeRun, [Parameter(Mandatory)][scriptblock]$AfterRun)
    while ($true) {
        Show-MigrationStatus
        Write-Host ""
        Write-Host "What would you like to do?" -ForegroundColor Cyan
        Write-Host "  1) Start / continue the migration   (every enabled stage not yet completed)"
        Write-Host "  2) Run specific stages               (choose stages; optionally only some companies or items)"
        Write-Host "  3) Fix failed items                  (retry only what failed, in the stages that have failures)"
        Write-Host "  4) Change settings"
        Write-Host "  5) Open the manual actions report"
        Write-Host "  0) Exit                              (functions stay loaded in this window)"
        $choice = Read-MenuNumber -Prompt 'Choice' -Max 5
        if ($choice -eq 0) { return }
        try {
        switch ($choice) {
            1 {
                if (-not (& $BeforeRun)) { continue }
                Set-MigrationRunOptions -Mode Full -Resume ([bool](Get-MigrationContext).Settings['ResumePrevious'])
                & $AfterRun (Invoke-Migration)
            }
            2 {
                $stages = Select-MigrationStagesFromMenu
                if (-not $stages.Count) { continue }
                $repair = Read-YesNo -Prompt 'Only retry items that failed before (repair)?' -Default $false
                $filter = Read-MigrationFilter
                if (-not (& $BeforeRun)) { continue }
                Set-MigrationRunOptions -Mode $(if ($repair) { 'Repair' } else { 'Full' }) -ITGIds $filter.ITGIds -CompanyITGIds $filter.CompanyITGIds
                & $AfterRun (Invoke-Migration -Stages $stages)
            }
            3 {
                $withFailures = @(Get-MigrationStageRegistry | Where-Object { (Get-StageFailureCount -Stage $_) -gt 0 })
                if (-not $withFailures.Count) { Write-Host "Nothing recorded as failed." -ForegroundColor Green; continue }
                Write-Host "Stages with failed items: $(($withFailures | ForEach-Object { "$($_.Name) ($(Get-StageFailureCount -Stage $_))" }) -join ', ')"
                if (-not (Read-YesNo -Prompt 'Retry them now?' -Default $true)) { continue }
                if (-not (& $BeforeRun)) { continue }
                Set-MigrationRunOptions -Mode Repair
                & $AfterRun (Invoke-Migration -Stages @($withFailures.Name))
            }
            4 { & $OnSettingsChanged }
            5 {
                $report = Join-Path (Get-MigrationContext).LogsPath 'ManualActions.html'
                if (Test-Path -LiteralPath $report) { if ($IsWindows) { Start-Process $report } else { Write-Host $report } }
                else { Write-Host "No report yet; it is written after each run." -ForegroundColor Yellow }
            }
        }
        } catch {
            # Keep the menu alive; the run manifest and logs already hold whatever completed.
            Write-Host "Stopped: $($_.Exception.Message)" -ForegroundColor Red
        }
    }
}

function Invoke-MigrationSettingsMenu {
    # Edit one section (or everything) of the settings; returns the updated settings, or $null if nothing changed.
    param([Parameter(Mandatory)][hashtable]$Settings, [Parameter(Mandatory)][string]$Path)
    $sections = @(Get-MigrationSettingsSchema | ForEach-Object Section | Select-Object -Unique)
    $i = 0
    foreach ($s in $sections) { $i++; Write-Host ("  {0}) {1}" -f $i, $s) }
    Write-Host ("  {0}) Everything, including advanced options" -f ($i + 1))
    Write-Host "  0) Back"
    $c = Read-MenuNumber -Prompt 'Which settings' -Max ($i + 1)
    if ($c -eq 0) { return $null }
    if ($c -eq $i + 1) { return (Invoke-MigrationSetup -Settings $Settings -Path $Path -Advanced) }
    return (Invoke-MigrationSetup -Settings $Settings -Path $Path -Advanced -Section $sections[$c - 1])
}
#endregion
