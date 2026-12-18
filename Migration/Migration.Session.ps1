# Session setup shared by the menu and unattended runs: settings -> modules -> context, pre-flight checks, run summary.

function Initialize-MigrationSession {
    <#
    Loads settings (running guided setup when anything required is missing, or when -Setup), publishes them, checks
    the IT Glue export, loads the API modules and creates the run context. Safe to call again after settings change.
    #>
    param([switch]$Setup, [switch]$Unattended)
    $resolved = Resolve-MigrationSettings -Setup:$Setup -NonInteractive:$Unattended
    Publish-MigrationSettings -Settings $resolved

    $exportCheck = Test-MigrationExport -Settings $resolved
    foreach ($w in $exportCheck.Warnings) { Write-Warning $w }
    if ($exportCheck.Problems.Count -gt 0) { throw "IT Glue export check failed:`n - $($exportCheck.Problems -join "`n - ")`nFix the export folder (menu: Change settings > Files) and run again." }

    $global:CurrentVersion = Set-ExternalModulesInitialized -HuduApiSource ($resolved['HuduApiSource'] ?? 'Gallery') `
        -RequiredHuduVersion ([version]'2.42.0') -DisallowedVersions @([version]'2.37.0') -HuduBaseURL $resolved['HuduBaseDomain'] -HuduAPIKey $global:HuduAPIKey
    # Rebuild the IT Glue link patterns for this IT Glue URL (the file's functions are loaded once at startup).
    . (Join-Path $global:MigrationRoot 'Private/ConvertTo-HuduURL.ps1')
    Get-Variable -Scope 0 | Where-Object { $_.Name -like '*PatternToMatch*' -or $_.Name -eq 'EscapedITGURL' } | ForEach-Object { Set-Variable -Name $_.Name -Scope Global -Value $_.Value }
    $global:FontAwesomeUpgrade = Get-FontAwesomeMap

    $ctx = New-MigrationContext -LogsPath $resolved['MigrationLogs'] -Settings $resolved -Resume:([bool]$resolved['ResumePrevious'])
    $global:MigrationLogs = $resolved['MigrationLogs']
    $global:ErroredItemsFolder = Get-EnsuredPath -path (Join-Path $resolved['MigrationLogs'] 'debug')
    $global:JobStartTime = @{}; $global:MigrationJobTimeline = [System.Collections.ArrayList]@()
    $global:MigrationPreflightPassed = $false
    return $ctx
}

function Invoke-MigrationPreflight {
    <#
    Once per session before the first run: API key scopes, disk space, and (first migration only) backup confirmation.
    Also asks for the IT Glue JWT when checklists or password folders are enabled (not saved: it expires quickly).
    Returns $true to go ahead.
    #>
    $ctx = Get-MigrationContext
    if (-not $global:MigrationPreflightPassed) {
        Write-Host "Checking API key scopes" -ForegroundColor DarkCyan
        if ($true -ne (Test-HuduAPIKeyScope)) {
            Write-Host "The Hudu API key needs password access. Update the key scope (menu: Change settings > Connections for a new key)." -ForegroundColor Red
            return $false
        }
        if ($true -ne (Test-ITGlueAPIKeyPasswordScope)) {
            # Password values come from the export's passwords.csv; the IT Glue API is only a fallback for passwords missing from it.
            if (Test-Path -LiteralPath (Join-Path $ctx.Settings['ITGLueExportPath'] 'passwords.csv')) {
                Write-Host "The IT Glue API key has no password access. Password values will come from passwords.csv only; passwords missing from it will have no value." -ForegroundColor Yellow
            } else {
                Write-Host "The IT Glue API key has no password access and the export has no passwords.csv, so there is no source for password values. Re-export with passwords, or give the key password access." -ForegroundColor Red
                return $false
            }
        }
        $disk = Test-ITGlueExportDiskSpace -ExportPath $ctx.Settings['ITGLueExportPath'] -TargetPath $ctx.LogsPath -BufferPercent 15 -Detailed
        Write-Host $disk.Message -ForegroundColor $(if ($disk.Success) { 'Green' } else { 'Red' })
        if (-not $disk.Success) { return $false }
        $firstRun = -not (Test-Path -LiteralPath $ctx.ManifestPath) -and -not (Test-Path -LiteralPath (Join-Path $ctx.LogsPath 'Companies.json'))
        if ($firstRun -and (Test-MigrationCanPrompt)) {
            Write-Host $BackupSafetyText -ForegroundColor DarkCyan
            Write-Host $LiabilityWarning -ForegroundColor Red
            if (-not (Read-YesNo -Prompt 'Have you taken a backup / snapshot of Hudu?' -Default $false)) { Write-Host "Take a backup first." -ForegroundColor Yellow; return $false }
        }
        $global:MigrationPreflightPassed = $true
    }
    $needsJwt = ($true -eq $ctx.Settings['importChecklists'] -or $true -eq $ctx.Settings['importPasswordFolders'])
    if ($needsJwt -and [string]::IsNullOrWhiteSpace($global:ItglueJWT) -and (Test-MigrationCanPrompt)) {
        $jwt = Read-Host 'IT Glue JWT for checklists / password folders (copy it from the browser, see README; Enter = skip those this run)' -AsSecureString
        $plain = [System.Net.NetworkCredential]::new('', $jwt).Password
        if ($plain) { $global:ItglueJWT = $plain }
    }
    return $true
}

function Write-MigrationRunSummary {
    param([Parameter(Mandatory)]$Context, [string]$RunStatus)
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
        'Companies'                 = & $count $global:MatchedCompanies
        'Locations'                 = & $count $global:MatchedLocations
        'Websites'                  = & $count $global:MatchedWebsites
        'Configurations'            = & $count $global:MatchedConfigurations
        'IPAM Interfaces/Networks'  = Get-SafeCount $global:MatchedInterfaces
        'Contacts'                  = & $count $global:MatchedContacts
        'Layouts'                   = & $count $global:MatchedLayouts
        'Assets'                    = & $count $global:MatchedAssets
        'Articles'                  = & $count $global:MatchedArticles
        'Passwords'                 = & $count $global:MatchedPasswords
        'Password Folders'          = Get-SafeCount @($global:MatchedPasswordFolders | Where-Object { [int]($_.HuduPasswordFolder.ID) -gt 0 })
        'Passwords From Vault'      = @($global:VaultedPasswords).Count
        'Passwords Left Unvaulted'  = @($global:VaultedPasswords).Count - @($global:unvaultedMatches).Count
        'Relations Created'         = Get-SafeCount $global:NewRelationsCreated
        'Upload Fields Migrated'    = @($global:MatchedUploadFields).Count
        'Upload Fields Unresolved'  = @($global:UnresolvedUploadFields).Count
        'Checklists / Templates'    = $checklists.Count
        'Global Process Templates'  = @($checklists | Where-Object { $_.HuduProcedure -and -not $_.HuduProcedure.company_id }).Count
        'Company Process Templates' = @($checklists | Where-Object { $_.HuduProcedure -and $_.HuduProcedure.company_id }).Count
        'Process Runs'              = @($checklists | Where-Object { $_.HuduProcedureRun.id }).Count
    }
    $archived = [ordered]@{}
    foreach ($k in @('passwords', 'configs', 'assets', 'docs')) { $archived["$k archived"] = @($global:ArchivedResults.$k | Where-Object { $_ }).Count }
    $summary = Format-MigrationSummary -ScriptStartTime $Context.StartedAt.ToLocalTime() -CompletedAt $completedAt -Duration ($completedAt - $Context.StartedAt.ToLocalTime()) `
        -DebugFolder $global:ErroredItemsFolder -MigrationLogs $Context.LogsPath -migratedItems $migrated -archivedItems $archived
    $stagesTable = ($Context.Results | ForEach-Object { "{0,-28} {1,-22} created {2}, updated {3}, matched {4}, skipped {5}, failed {6}" -f $_.Name, $_.Status, $_.Created, $_.Updated, $_.Matched, $_.Skipped, $_.Failed }) -join [Environment]::NewLine
    $summary = @("$summary", '-------------------------------------------------------', "Stages (run $($Context.RunId), $RunStatus)", '-------------------------------------------------------', $stagesTable) -join [Environment]::NewLine
    $summary | Out-File (Join-Path $Context.LogsPath 'MigrationSummary.txt') -Encoding utf8
    $report = Join-Path $Context.LogsPath 'ManualActions.html'
    Format-ManualActionsReport -ManualActions $global:ManualActions -OutputPath $report -summary $summary
    Write-Host $summary -ForegroundColor DarkCyan
    Write-Host "Run finished: $RunStatus. Manual actions report: $report" -ForegroundColor $(switch ($RunStatus) { 'completed' { 'Green' } 'completed_with_errors' { 'Yellow' } default { 'Red' } })
    return $report
}
