<#
.SYNOPSIS
IT Glue -> Hudu migration.

.DESCRIPTION
Run it and follow the prompts:

    . .\ITGlue-Hudu-Migration.ps1

The first time, a guided setup asks for everything (connections, export folder, what to migrate, naming, scope,
optional status webhook) and saves it. After that you get a menu: start / continue the migration, run specific stages
(optionally only for some companies or items), fix failed items, change settings, open the manual actions report.
Progress is saved after every stage, so you can stop and come back at any time.

-Unattended is only for scheduled runs: no menu, no prompts, runs every enabled stage that hasn't completed yet.
#>
[CmdletBinding()]
param(
    [switch]$Unattended
)

if ($PSVersionTable.PSVersion.Major -lt 7) { throw "PowerShell 7 is required (run pwsh, not powershell)." }
$ErrorActionPreference = 'Continue'
$global:MigrationRoot = $PSScriptRoot
$global:MigrationUnattended = [bool]$Unattended
# Tells helper scripts that load logs on their own (standalone use) that this script manages state.
$global:FirstTimeLoad = 1

#region Load functions
. "$PSScriptRoot/Public/Init-OptionsAndLogs.ps1"
foreach ($f in @(
    'Private/Initialize-ImageMagik.ps1', 'Private/Invoke-ImageTest.ps1', 'Private/Import-ITGlueItems.ps1', 'Private/Find-MigratedItem.ps1', 'Private/Get-FontAwesomeMap.ps1',
    'Private/ConvertTo-HuduURL.ps1',
    'Public/Add-HuduRelation.ps1', 'Public/Write-TimedMessage.ps1', 'Public/Get-CastIfNumeric.ps1', 'Public/Start-ArticleStubs.ps1', 'Public/Get-PasswordFolders.ps1',
    'Public/Set-MigrationScope.ps1', 'Public/Get-Checklists.ps1', 'Public/Normalize-String.ps1', 'Public/Normalize-And-ConvertImage.ps1', 'Public/Get-ITGFieldPopulated.ps1',
    'Public/JWT-Auth.ps1', 'Public/NetworkInformation.ps1', 'Public/PreFlightTests.ps1', 'Public/ReplaceAttachmentLinks.ps1', 'Public/Timed-Job.ps1',
    'Public/Add-OptionalFlags.ps1', 'Public/Sync-HuduLayoutFields.ps1', 'Public/Repair-HuduAssetPopulation.ps1',
    'Migration/Migration.Core.ps1', 'Migration/Migration.Webhook.ps1', 'Migration/Migration.Settings.ps1', 'Migration/Migration.Engine.ps1',
    'Migration/Migration.Session.ps1', 'Migration/Migration.Menu.ps1'
)) { . (Join-Path $PSScriptRoot $f) }
foreach ($stageFile in (Get-ChildItem -Path (Join-Path $PSScriptRoot 'Migration/Stages') -Filter '*.ps1' | Sort-Object Name)) { . $stageFile.FullName }
#endregion

Write-Host $InvocationWelcomeText -ForegroundColor Green
$null = Initialize-MigrationSession -Unattended:$Unattended

if ($Unattended) {
    if (-not (Invoke-MigrationPreflight)) { throw "Pre-flight checks failed." }
    $status = Invoke-Migration
    $null = Write-MigrationRunSummary -Context (Get-MigrationContext) -RunStatus $status
    return
}

Show-MigrationMenu `
    -BeforeRun { Invoke-MigrationPreflight } `
    -AfterRun {
        param($status)
        $report = Write-MigrationRunSummary -Context (Get-MigrationContext) -RunStatus $status
        if ($IsWindows -and (Read-YesNo -Prompt 'Open the manual actions report?' -Default $false)) { Start-Process $report }
    } `
    -OnSettingsChanged {
        $ctx = Get-MigrationContext
        $updated = Invoke-MigrationSettingsMenu -Settings $ctx.Settings -Path $ctx.Settings['__SettingsPath']
        if ($updated) { $null = Initialize-MigrationSession; Write-Host "Settings reloaded." -ForegroundColor Green }
    }
Write-Host "Exited the menu. Everything stays loaded: run '. .\ITGlue-Hudu-Migration.ps1' to return to it." -ForegroundColor DarkGray
