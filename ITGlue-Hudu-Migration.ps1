<#
.SYNOPSIS
IT Glue -> Hudu migration. Guided setup on first run, then every enabled stage in order, resuming automatically.

.EXAMPLE
. .\ITGlue-Hudu-Migration.ps1
Guided setup (first run), then the full migration. Re-running skips stages already completed.

.EXAMPLE
. .\ITGlue-Hudu-Migration.ps1 -Stages Assets -Mode Repair
Retries only the assets whose creation or population failed.

.EXAMPLE
. .\ITGlue-Hudu-Migration.ps1 -Stages Passwords -ITGIds 123,456
Runs one stage for specific IT Glue items.

.EXAMPLE
. .\ITGlue-Hudu-Migration.ps1 -LoadOnly
Loads functions, settings and saved state without running anything; then e.g. Invoke-MigrationStage -Name Contacts.

.NOTES
See docs/ARCHITECTURE.md (stages, state files, matching, webhook) and docs/REFACTOR-PLAN.md.
#>
[CmdletBinding()]
param(
    # Run exactly these stages (registry order), even if completed before. Default: every enabled stage, resuming.
    [string[]]$Stages,
    [ValidateSet('Full', 'Repair', 'Incremental')][string]$Mode = 'Full',
    # Limit stages to these IT Glue item IDs / these IT Glue organization IDs.
    [string[]]$ITGIds = @(),
    [string[]]$CompanyITGIds = @(),
    [string]$SettingsPath,
    # Re-run guided setup (-AdvancedSetup also asks the advanced settings).
    [switch]$Setup,
    [switch]$AdvancedSetup,
    # Load everything, run nothing.
    [switch]$LoadOnly,
    # Never prompt (scheduled/automated runs); missing settings are an error.
    [switch]$Unattended,
    # Run every planned stage even if completed in an earlier run.
    [switch]$NoResume,
    [switch]$ListStages
)

if ($PSVersionTable.PSVersion.Major -lt 7) { throw "PowerShell 7 is required." }
if ($MyInvocation.InvocationName -ne '.') {
    Write-Warning "Tip: dot-source the script ('. .\ITGlue-Hudu-Migration.ps1') so its functions and state stay loaded for repair or single-stage runs afterwards."
}
$ErrorActionPreference = 'Continue'
$global:MigrationRoot = $PSScriptRoot
$global:MigrationUnattended = [bool]$Unattended
# Tells helper scripts that load logs on their own (standalone use) that the orchestrator manages state.
$global:FirstTimeLoad = 1

#region Load functions
. "$PSScriptRoot/Public/Init-OptionsAndLogs.ps1"
foreach ($f in @(
    'Private/Initialize-ImageMagik.ps1', 'Private/Invoke-ImageTest.ps1', 'Private/Import-ITGlueItems.ps1', 'Private/Find-MigratedItem.ps1', 'Private/Get-FontAwesomeMap.ps1',
    'Public/Add-HuduRelation.ps1', 'Public/Write-TimedMessage.ps1', 'Public/Get-CastIfNumeric.ps1', 'Public/Start-ArticleStubs.ps1', 'Public/Get-PasswordFolders.ps1',
    'Public/Set-MigrationScope.ps1', 'Public/Get-Checklists.ps1', 'Public/Normalize-String.ps1', 'Public/Normalize-And-ConvertImage.ps1', 'Public/Get-ITGFieldPopulated.ps1',
    'Public/JWT-Auth.ps1', 'Public/NetworkInformation.ps1', 'Public/PreFlightTests.ps1', 'Public/ReplaceAttachmentLinks.ps1', 'Public/Timed-Job.ps1',
    'Public/Add-OptionalFlags.ps1', 'Public/Sync-HuduLayoutFields.ps1', 'Public/Repair-HuduAssetPopulation.ps1',
    'Migration/Migration.Core.ps1', 'Migration/Migration.Webhook.ps1', 'Migration/Migration.Settings.ps1', 'Migration/Migration.Engine.ps1'
)) { . (Join-Path $PSScriptRoot $f) }
foreach ($stageFile in (Get-ChildItem -Path (Join-Path $PSScriptRoot 'Migration/Stages') -Filter '*.ps1' | Sort-Object Name)) { . $stageFile.FullName }
#endregion

if ($ListStages) {
    foreach ($s in Get-MigrationStageRegistry) { Write-Host ("{0,4}  {1,-30} {2,-26} {3}" -f $s.Number, $s.Name, $(if ($s.EnabledSetting) { "[$($s.EnabledSetting)]" } elseif ($s.EnabledWhen) { '[conditional]' } else { '' }), $s.Description) }
    return
}

#region Settings, modules, pre-flight
Write-Host $InvocationWelcomeText -ForegroundColor Green
$resolved = Resolve-MigrationSettings -Path $SettingsPath -Setup:($Setup -or $AdvancedSetup) -Advanced:$AdvancedSetup -NonInteractive:$Unattended
Publish-MigrationSettings -Settings $resolved

$exportCheck = Test-MigrationExport -Settings $resolved
foreach ($w in $exportCheck.Warnings) { Write-Warning $w }
if ($exportCheck.Problems.Count -gt 0) { throw "IT Glue export check failed:`n - $($exportCheck.Problems -join "`n - ")" }

$global:CurrentVersion = Set-ExternalModulesInitialized -HuduApiSource ($resolved['HuduApiSource'] ?? 'Gallery') `
    -RequiredHuduVersion ([version]'2.42.0') -DisallowedVersions @([version]'2.37.0') -HuduBaseURL $resolved['HuduBaseDomain'] -HuduAPIKey $global:HuduAPIKey
. "$PSScriptRoot/Private/ConvertTo-HuduURL.ps1"          # builds the link patterns from $ITGURL
$global:FontAwesomeUpgrade = Get-FontAwesomeMap

$context = New-MigrationContext -LogsPath $resolved['MigrationLogs'] -Mode $Mode -ITGIds $ITGIds -CompanyITGIds $CompanyITGIds -Settings $resolved `
    -Resume:([bool]$resolved['ResumePrevious'] -and -not $NoResume)
$global:MigrationLogs = $resolved['MigrationLogs']
$global:ErroredItemsFolder = Get-EnsuredPath -path (Join-Path $resolved['MigrationLogs'] 'debug')
$global:JobStartTime = @{}; $global:MigrationJobTimeline = [System.Collections.ArrayList]@()

if ($LoadOnly) {
    Write-Host "Loaded. Run a stage with e.g. 'Invoke-MigrationStage -Name Assets -Mode Repair', or all with 'Invoke-Migration'. Stages: $((Get-MigrationStageRegistry).Name -join ', ')" -ForegroundColor Green
    return
}

Write-Host "Checking API key scopes" -ForegroundColor DarkCyan
if ($true -ne (Test-ITGlueAPIKeyPasswordScope) -or $true -ne (Test-HuduAPIKeyScope)) { throw "The IT Glue and Hudu API keys both need password access. Update the key scopes and run again." }
$disk = Test-ITGlueExportDiskSpace -ExportPath $resolved['ITGLueExportPath'] -TargetPath $resolved['MigrationLogs'] -BufferPercent 15 -Detailed
Write-Host $disk.Message -ForegroundColor $(if ($disk.Success) { 'Green' } else { 'Red' })
if (-not $disk.Success) { throw "Not enough disk space for migration artifacts. Free space or move MigrationLogs." }

$firstRun = -not (Test-Path -LiteralPath $context.ManifestPath) -and -not (Test-Path -LiteralPath (Join-Path $context.LogsPath 'Companies.json'))
if ($firstRun -and (Test-MigrationCanPrompt)) {
    Write-Host $BackupSafetyText -ForegroundColor DarkCyan
    Write-Host $LiabilityWarning -ForegroundColor Red
    $ok = Read-Host "Have you taken a backup / snapshot of Hudu? [y/N]"
    if ($ok -notmatch '^(y|yes)$') { throw "Take a backup of Hudu, then run again." }
}
#endregion

#region Run
$runStatus = Invoke-Migration -Stages $Stages

function Write-MigrationRunSummary {
    param($Context, [string]$RunStatus)
    $completedAt = Get-Date
    foreach ($s in @('Companies', 'Locations', 'Websites', 'Configurations', 'Contacts', 'Layouts', 'Assets', 'Passwords')) { $null = Get-MigrationState -Name $s }
    $null = Get-MigrationState -Name Articles
    $count = { param($l) @($l | Where-Object { Get-HuduIdFromRecord $_ }).Count }
    foreach ($aux in @(@{ Name = 'UnvaultedPasswords'; V = $global:unvaultedMatches }, @{ Name = 'passwordfolders'; V = $global:MatchedPasswordFolders }, @{ Name = 'UploadFields'; V = $global:MatchedUploadFields },
            @{ Name = 'UnresolvedUploadFields'; V = $global:UnresolvedUploadFields }, @{ Name = 'checklists'; V = $global:MatchedChecklists }, @{ Name = 'Interfaces-IPAM'; V = $global:MatchedInterfaces })) {
        if ($null -ne $aux.V) { $aux.V | ConvertTo-Json -Depth 75 | Out-File (Join-Path $Context.LogsPath "created-$($aux.Name).json") }
    }
    $checklists = @($global:MatchedChecklists | Where-Object { $_ })
    $migrated = [ordered]@{
        'Companies'                     = & $count $global:MatchedCompanies
        'Locations'                     = & $count $global:MatchedLocations
        'Websites'                      = & $count $global:MatchedWebsites
        'Configurations'                = & $count $global:MatchedConfigurations
        'IPAM Interfaces/Networks'      = Get-SafeCount $global:MatchedInterfaces
        'Contacts'                      = & $count $global:MatchedContacts
        'Layouts'                       = & $count $global:MatchedLayouts
        'Assets'                        = & $count $global:MatchedAssets
        'Articles'                      = & $count $global:MatchedArticles
        'Passwords'                     = & $count $global:MatchedPasswords
        'Password Folders'              = Get-SafeCount @($global:MatchedPasswordFolders | Where-Object { [int]($_.HuduPasswordFolder.ID) -gt 0 })
        'Passwords From Vault'          = @($global:VaultedPasswords).Count
        'Passwords Left Unvaulted'      = @($global:VaultedPasswords).Count - @($global:unvaultedMatches).Count
        'Relations Created'             = Get-SafeCount $global:NewRelationsCreated
        'Upload Fields Migrated'        = @($global:MatchedUploadFields).Count
        'Upload Fields Unresolved'      = @($global:UnresolvedUploadFields).Count
        'Checklists / Templates'        = $checklists.Count
        'Global Process Templates'      = @($checklists | Where-Object { $_.HuduProcedure -and -not $_.HuduProcedure.company_id }).Count
        'Company Process Templates'     = @($checklists | Where-Object { $_.HuduProcedure -and $_.HuduProcedure.company_id }).Count
        'Process Runs'                  = @($checklists | Where-Object { $_.HuduProcedureRun.id }).Count
    }
    $archived = [ordered]@{}
    foreach ($k in @('passwords', 'configs', 'assets', 'docs')) { $archived["$k archived"] = @($global:ArchivedResults.$k | Where-Object { $_ }).Count }
    $summary = Format-MigrationSummary -ScriptStartTime $Context.StartedAt.ToLocalTime() -CompletedAt $completedAt -Duration ($completedAt - $Context.StartedAt.ToLocalTime()) `
        -DebugFolder $global:ErroredItemsFolder -MigrationLogs $Context.LogsPath -migratedItems $migrated -archivedItems $archived
    $stagesTable = ($Context.Results | Select-Object Name, Status, Created, Updated, Matched, Skipped, Failed, ManualActions | Format-Table -AutoSize | Out-String).TrimEnd()
    $summary = @("$summary", '-------------------------------------------------------', "Stages (run $($Context.RunId), $RunStatus)", '-------------------------------------------------------', $stagesTable) -join [Environment]::NewLine
    $summary | Out-File (Join-Path $Context.LogsPath 'MigrationSummary.txt') -Encoding utf8
    $report = Join-Path $Context.LogsPath 'ManualActions.html'
    Format-ManualActionsReport -ManualActions $global:ManualActions -OutputPath $report -summary $summary
    Write-Host $summary -ForegroundColor DarkCyan
    return $report
}

$report = Write-MigrationRunSummary -Context $context -RunStatus $runStatus
Write-Host "Run finished: $runStatus. Manual actions: $report" -ForegroundColor $(switch ($runStatus) { 'completed' { 'Green' } 'completed_with_errors' { 'Yellow' } default { 'Red' } })
if ((Test-MigrationCanPrompt) -and $IsWindows -and (Test-Path -LiteralPath $report)) { Start-Process $report }
#endregion
