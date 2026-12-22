# Settings: schema, load order, guided setup, export checks, publishing to the session.
# One source of settings: the settings file, written by the guided setup.

if ($IsWindows) { $global:MigrationSettingsRoot = Join-Path $env:APPDATA 'HuduMigration' }
else { $global:MigrationSettingsRoot = Join-Path $HOME '.config/HuduMigration' }
$global:MigrationDefaultSettingsPath = Join-Path $global:MigrationSettingsRoot 'settings.json'

#region Schema
function New-MigrationSettingDef {
    param(
        [string]$Name, [string]$Section, [string]$Prompt,
        [ValidateSet('String', 'Bool', 'Choice', 'Secret', 'Url', 'Path', 'StringList')][string]$Type = 'String',
        $Default = $null, [string[]]$Choices = @(), [switch]$Required, [switch]$Advanced,
        [scriptblock]$AskWhen, [scriptblock]$Validate, [string[]]$Variables = @(), [string]$Help
    )
    [pscustomobject]@{
        Name = $Name; Section = $Section; Prompt = $Prompt; Type = $Type; Default = $Default; Choices = $Choices
        Required = [bool]$Required; Advanced = [bool]$Advanced; AskWhen = $AskWhen; Validate = $Validate
        Variables = @($(if ($Variables.Count) { $Variables } else { @($Name) })); Help = $Help
    }
}

function Get-MigrationSettingsSchema {
    $notInternal = { $true -ne $args[0]['PlaceInternalDocsInInternalCompany'] }
    @(
        New-MigrationSettingDef -Name HuduBaseDomain -Section 'Connections' -Type Url -Required -Prompt 'Hudu base URL (e.g. https://yourinstance.huducloud.com)'
        New-MigrationSettingDef -Name HuduAPIKey -Section 'Connections' -Type Secret -Required -Prompt 'Hudu API key (Admin > API Keys; needs password access)' `
            -Validate { "$($args[0])".Length -eq 24 } -Help 'Hudu API keys are 24 characters.'
        New-MigrationSettingDef -Name HuduApiSource -Section 'Connections' -Type Choice -Choices @('Gallery', 'Fork') -Default 'Gallery' -Advanced `
            -Prompt 'HuduAPI module source (Gallery = latest stable from PSGallery; Fork = Hudu GitHub fork)'
        New-MigrationSettingDef -Name ITGURL -Section 'Connections' -Type Url -Required -Prompt 'IT Glue URL (e.g. https://your-company.itglue.com)'
        New-MigrationSettingDef -Name ITGCustomDomains -Section 'Connections' -Advanced -Prompt 'Other IT Glue hostnames to rewrite links for, comma separated (custom branded domains), or blank'
        New-MigrationSettingDef -Name ITGAPIEndpoint -Section 'Connections' -Type Choice -Required -Choices @('https://api.itglue.com', 'https://api.eu.itglue.com', 'https://api.au.itglue.com') -Default 'https://api.itglue.com' `
            -Variables @('ITGAPIEndpoint', 'ITGBaseURI') -Prompt 'IT Glue API endpoint for your region'
        New-MigrationSettingDef -Name ITGKey -Section 'Connections' -Type Secret -Required -Prompt 'IT Glue API key (password access only needed for passwords missing from passwords.csv)' `
            -Validate { "$($args[0])".Length -in 100..105 } -Help 'IT Glue API keys are 101-104 characters.'

        New-MigrationSettingDef -Name ITGLueExportPath -Section 'Files' -Type Path -Required -Prompt 'Folder of the extracted IT Glue export (contains organizations.csv, documents.csv, passwords.csv)' `
            -Variables @('ITGLueExportPath') -Validate { Test-Path -LiteralPath (Join-Path $args[0] 'organizations.csv') } -Help 'organizations.csv was not found in that folder.'
        New-MigrationSettingDef -Name MigrationLogs -Section 'Files' -Type Path -Prompt 'Folder for migration logs and progress (press Enter for the default)'

        New-MigrationSettingDef -Name InternalCompany -Section 'Knowledge base' -Required -Prompt 'Exact name of the IT Glue organization that is your own company'
        New-MigrationSettingDef -Name PlaceInternalDocsInInternalCompany -Section 'Knowledge base' -Type Bool -Default $false -Prompt 'Keep your company''s documents under that company (No = move them to the Global KB)'
        New-MigrationSettingDef -Name GlobalKBFolder -Section 'Knowledge base' -Type Choice -Choices @('n', 'y') -Default 'n' -AskWhen $notInternal -Prompt 'Put Global KB documents into a subfolder named after your company'
        New-MigrationSettingDef -Name IncludeIgnoredFirstArticleDirectory -Section 'Knowledge base' -Type Bool -Default $false -Advanced -Prompt 'Keep the top-level export folder when recreating article folders'

        New-MigrationSettingDef -Name ImportCompanies -Section 'What to migrate' -Type Bool -Default $true -Prompt 'Companies'
        New-MigrationSettingDef -Name ImportLocations -Section 'What to migrate' -Type Bool -Default $true -Prompt 'Locations'
        New-MigrationSettingDef -Name ImportDomains -Section 'What to migrate' -Type Bool -Default $true -Prompt 'Domains (as Hudu websites)'
        New-MigrationSettingDef -Name DisableWebsiteMonitoring -Section 'What to migrate' -Type Bool -Default $true -AskWhen { $true -eq $args[0]['ImportDomains'] } -Prompt 'Leave website monitoring off for migrated websites'
        New-MigrationSettingDef -Name ImportConfigurations -Section 'What to migrate' -Type Bool -Default $true -Prompt 'Configurations'
        New-MigrationSettingDef -Name SplitConfigurations -Section 'What to migrate' -Type Bool -Default $false -AskWhen { $true -eq $args[0]['ImportConfigurations'] } -Prompt 'One Hudu layout per configuration type (No = a single Configurations layout)'
        New-MigrationSettingDef -Name ImportConfigInterfaces -Section 'What to migrate' -Type Bool -Default $false -AskWhen { $true -eq $args[0]['ImportConfigurations'] } -Prompt 'Configuration interfaces into IPAM (slow)'
        New-MigrationSettingDef -Name ImportContacts -Section 'What to migrate' -Type Bool -Default $true -Prompt 'Contacts'
        New-MigrationSettingDef -Name ImportFlexibleAssetLayouts -Section 'What to migrate' -Type Bool -Default $true -Prompt 'Flexible asset layouts'
        New-MigrationSettingDef -Name ImportFlexibleAssets -Section 'What to migrate' -Type Bool -Default $true -Prompt 'Flexible assets'
        New-MigrationSettingDef -Name ImportArticles -Section 'What to migrate' -Type Bool -Default $true -Prompt 'Documents (as Hudu articles)'
        New-MigrationSettingDef -Name ImportPasswords -Section 'What to migrate' -Type Bool -Default $true -Prompt 'Passwords'
        New-MigrationSettingDef -Name importPasswordFolders -Section 'What to migrate' -Type Bool -Default $false -Prompt 'Password folders (needs an IT Glue JWT at run time)'
        New-MigrationSettingDef -Name GlobalPasswordFolderMode -Section 'What to migrate' -Type Bool -Default $true -AskWhen { $true -eq $args[0]['importPasswordFolders'] } -Prompt 'Create password folders globally (No = per company)'
        New-MigrationSettingDef -Name companyPasswordFolderAttributionMove -Section 'What to migrate' -Type Bool -Default $true -AskWhen { $true -eq $args[0]['importPasswordFolders'] -and $true -eq $args[0]['GlobalPasswordFolderMode'] } -Prompt 'Move folders whose passwords all belong to one company into that company'
        New-MigrationSettingDef -Name FolderNamingMode -Section 'What to migrate' -Type Choice -Choices @('Name Based on Full Path with Delimiter', 'Name Based on Root-Level-Directory', 'Name Based on Current/Leaf-Level Directory') `
            -Default 'Name Based on Full Path with Delimiter' -AskWhen { $true -eq $args[0]['importPasswordFolders'] } -Prompt 'Hudu has one folder level; name nested IT Glue password folders by'
        New-MigrationSettingDef -Name ImportSslCertificates -Section 'What to migrate' -Type Bool -Default $true -Prompt 'SSL certificates from the export CSV, into the HuduCertificateBot layout (skipped when the export has no SSL CSV)'
        New-MigrationSettingDef -Name importChecklists -Section 'What to migrate' -Type Bool -Default $false -Prompt 'Checklists (needs an IT Glue JWT at run time)'

        New-MigrationSettingDef -Name ConPromptPrefix -Section 'Naming' -Variables @('ConfigurationPrefix') -Prompt 'Prefix for configuration layout names (e.g. ITGlue-), or blank'
        New-MigrationSettingDef -Name FAPromptPrefix -Section 'Naming' -Variables @('FlexibleLayoutPrefix') -Prompt 'Prefix for flexible asset layout names (e.g. ITGlue-), or blank'
        New-MigrationSettingDef -Name ConImportAssetLayoutName -Section 'Naming' -Default 'People' -AskWhen { $true -eq $args[0]['ImportContacts'] } `
            -Prompt 'Hudu asset layout name for contacts (an existing layout with this name is used)'
        New-MigrationSettingDef -Name LocImportAssetLayoutName -Section 'Naming' -Default 'Locations' -AskWhen { $true -eq $args[0]['ImportLocations'] } `
            -Prompt 'Hudu asset layout name for locations (an existing layout with this name is used)'
        New-MigrationSettingDef -Name ConfigMigrationName -Section 'Naming' -Default 'Configurations' -AskWhen { $true -eq $args[0]['ImportConfigurations'] -and $true -ne $args[0]['SplitConfigurations'] } `
            -Prompt 'Hudu asset layout name for configurations (the configuration prefix is added in front)'
        New-MigrationSettingDef -Name IncludeITGlueID -Section 'Naming' -Type Bool -Default $true -Prompt 'Add ITGlue ID / URL fields to Locations, Configurations and Contacts layouts (needed to match them on re-runs)'
        New-MigrationSettingDef -Name LayoutCollisionPolicy -Section 'Naming' -Type Choice -Choices @('Stop', 'Merge') -Default 'Stop' `
            -Prompt 'When a Hudu layout with the target name already exists: Stop before migrating, or Merge (add missing fields, never remove)'
        New-MigrationSettingDef -Name SslCertificatesLayoutName -Section 'Naming' -Default 'SSL Certificates' -AskWhen { $true -eq $args[0]['ImportSslCertificates'] } `
            -Prompt 'Hudu asset layout name for SSL certificates (the layout HuduCertificateBot created)'
        New-MigrationSettingDef -Name SslCertificatesCsv -Section 'Files' -Advanced -AskWhen { $true -eq $args[0]['ImportSslCertificates'] } `
            -Prompt 'SSL certificates CSV in the export (blank = the one CSV whose name contains "ssl")'
        New-MigrationSettingDef -Name skipIntegratorLayouts -Section 'Naming' -Type Bool -Default $false -Prompt 'Skip integrator layouts ("(auto)", "(Liongard)")'

        New-MigrationSettingDef -Name ScopedMigration -Section 'Scope' -Type Bool -Default $false -Prompt 'Limit the migration to selected companies'
        New-MigrationSettingDef -Name ScopedCompanyITGIds -Section 'Scope' -Type StringList -AskWhen { $true -eq $args[0]['ScopedMigration'] } `
            -Prompt 'IT Glue organization IDs in scope, comma separated (blank = pick from a list when Companies first runs)'
        New-MigrationSettingDef -Name MergedOrganizationTypes -Section 'Scope' -Type Bool -Default $false -Prompt 'Put every company of some IT Glue organization types into one existing Hudu company'
        New-MigrationSettingDef -Name MergedOrganizationTypeNames -Section 'Scope' -Type StringList -AskWhen { $true -eq $args[0]['MergedOrganizationTypes'] } `
            -Prompt 'IT Glue organization type names to merge, comma separated (blank = pick from a list when Companies first runs)'
        New-MigrationSettingDef -Name MergedOrganizationTargetCompanyId -Section 'Scope' -AskWhen { $true -eq $args[0]['MergedOrganizationTypes'] } `
            -Prompt 'Hudu company ID to put those companies into (blank = ask when Companies first runs)'

        New-MigrationSettingDef -Name AllowEmptyPasswords -Section 'Behaviour' -Type Bool -Default $true -Advanced -Prompt 'Create passwords whose value is empty (vaulted) with a placeholder to fill later'
        New-MigrationSettingDef -Name allowSettingFlagsAndTypes -Section 'Behaviour' -Type Bool -Default $false -Advanced -Prompt 'Set Hudu flags / flag types during wrap-up'
        New-MigrationSettingDef -Name OptionalImageAnchorReplace -Section 'Behaviour' -Type Bool -Default $true -Advanced -Prompt 'Rewrite links to hosted images in articles'
        New-MigrationSettingDef -Name NonInteractive -Section 'Behaviour' -Type Bool -Default $true -Prompt 'Run without pausing between stages'
        New-MigrationSettingDef -Name ResumePrevious -Section 'Behaviour' -Type Bool -Default $true -Prompt 'Resume automatically (skip stages already completed in this migration)'

        New-MigrationSettingDef -Name WebhookUrl -Section 'Status webhook' -Type Url -Prompt 'HTTPS URL to receive signed status updates per stage, or blank for none' `
            -Validate { [string]::IsNullOrWhiteSpace($args[0]) -or (Test-MigrationWebhookUrl -Url $args[0]) } -Help 'Must be an absolute https:// URL.'
        New-MigrationSettingDef -Name WebhookSecret -Section 'Status webhook' -Type Secret -AskWhen { -not [string]::IsNullOrWhiteSpace($args[0]['WebhookUrl']) } `
            -Prompt 'Webhook signing secret (shared with the receiver; used for the HMAC-SHA256 signature)' -Validate { "$($args[0])".Length -ge 16 } -Help 'Use at least 16 characters.'
    )
}
#endregion

#region Load / save
function Read-MigrationSettingsFile {
    param([Parameter(Mandatory)][string]$Path)
    $raw = Get-Content -LiteralPath $Path -Raw -ErrorAction Stop
    if ([string]::IsNullOrWhiteSpace($raw)) { return @{} }
    return ($raw | ConvertFrom-Json -AsHashtable -Depth 20)
}

function Save-MigrationSettingsFile {
    param([Parameter(Mandatory)][hashtable]$Settings, [Parameter(Mandatory)][string]$Path)
    $dir = Split-Path -Path $Path -Parent
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { $null = New-Item -ItemType Directory -Path $dir -Force }
    $ordered = [ordered]@{}
    foreach ($k in ($Settings.Keys | Where-Object { $_ -notlike '__*' } | Sort-Object)) { $ordered[$k] = $Settings[$k] }
    $ordered | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $Path -Encoding utf8
}

function ConvertTo-StoredSecret {
    # The value was just typed at a masked prompt (or comes from a test); it is converted once for encrypted storage.
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingConvertToSecureStringWithPlainText', '', Justification = 'Encrypts a value entered at a masked prompt for storage')]
    param([string]$Plain)
    if ([string]::IsNullOrEmpty($Plain)) { return $null }
    ConvertTo-SecureString -String $Plain -AsPlainText -Force | ConvertFrom-SecureString
}
function ConvertFrom-StoredSecret {
    param($Stored)
    if ([string]::IsNullOrWhiteSpace("$Stored")) { return $null }
    try { return [System.Net.NetworkCredential]::new('', ($Stored | ConvertTo-SecureString -ErrorAction Stop)).Password } catch { return $null }
}

function ConvertTo-SettingValue {
    param($Def, $Value)
    if ($null -eq $Value) { return $null }
    switch ($Def.Type) {
        'Bool' {
            if ($Value -is [bool]) { return $Value }
            $s = "$Value".Trim().ToLowerInvariant()
            if ($s -in @('true', 'yes', 'y', '1')) { return $true }
            if ($s -in @('false', 'no', 'n', '0', '2')) { return $false }
            return $null
        }
        'Url' { $s = "$Value".Trim() -replace '[\\/]+$', ''; if ($s -and $s -notmatch '^https?://') { $s = "https://$s" }; return $s }
        'StringList' { if ($Value -is [array]) { return @($Value | ForEach-Object { "$_".Trim() } | Where-Object { $_ }) }; return @("$Value" -split '[,;]' | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
        default { return $Value }
    }
}

#endregion

#region Guided setup
function Read-SettingFromUser {
    param($Def, $Current)
    $shown = if ($Def.Type -eq 'Secret') { if ($Current) { '(saved)' } else { '' } } elseif ($Def.Type -eq 'StringList') { (@($Current) -join ',') } else { "$Current" }
    while ($true) {
        switch ($Def.Type) {
            'Bool' {
                $dflt = if ($null -ne $Current) { [bool]$Current } else { [bool]$Def.Default }
                $answer = Read-Host "$($Def.Prompt) [$(if ($dflt) { 'Y/n' } else { 'y/N' })]"
                if ([string]::IsNullOrWhiteSpace($answer)) { return $dflt }
                $v = ConvertTo-SettingValue -Def $Def -Value $answer
                if ($null -ne $v) { return $v }
            }
            'Choice' {
                $dflt = $Current ?? $Def.Default
                for ($i = 0; $i -lt $Def.Choices.Count; $i++) { Write-Host ("  {0}) {1}{2}" -f ($i + 1), $Def.Choices[$i], $(if ($Def.Choices[$i] -eq $dflt) { '  (current)' })) }
                $answer = Read-Host "$($Def.Prompt) [1-$($Def.Choices.Count), Enter = $dflt]"
                if ([string]::IsNullOrWhiteSpace($answer) -and $dflt) { return $dflt }
                if ($answer -match '^\d+$' -and [int]$answer -ge 1 -and [int]$answer -le $Def.Choices.Count) { return $Def.Choices[[int]$answer - 1] }
                $byName = $Def.Choices | Where-Object { $_ -ieq $answer.Trim() } | Select-Object -First 1
                if ($byName) { return $byName }
            }
            'Secret' {
                $secure = Read-Host "$($Def.Prompt)$(if ($Current) { ' [Enter = keep saved value]' })" -AsSecureString
                $plain = [System.Net.NetworkCredential]::new('', $secure).Password
                if ([string]::IsNullOrEmpty($plain)) {
                    if ($Current) { return $Current }   # already stored form
                    if (-not $Def.Required) { return $null }
                } elseif (-not $Def.Validate -or (& $Def.Validate $plain)) {
                    return (ConvertTo-StoredSecret $plain)
                } else { Write-Host "  $($Def.Help)" -ForegroundColor Red; continue }
            }
            default {
                $answer = Read-Host "$($Def.Prompt)$(if ($shown) { " [Enter = $shown]" })"
                $value = if ([string]::IsNullOrWhiteSpace($answer)) { $Current ?? $Def.Default } else { ConvertTo-SettingValue -Def $Def -Value $answer }
                if ($Def.Required -and [string]::IsNullOrWhiteSpace("$value")) { Write-Host "  A value is required." -ForegroundColor Red; continue }
                if ($Def.Validate -and -not [string]::IsNullOrWhiteSpace("$value") -and -not (& $Def.Validate $value)) { Write-Host "  $($Def.Help)" -ForegroundColor Red; continue }
                return $value
            }
        }
        Write-Host "  Please answer again." -ForegroundColor Yellow
    }
}

function Invoke-MigrationSetup {
    <#
    Guided setup. Walks every section (or only -Section), showing current values as defaults, validates each answer,
    then saves. -Advanced also asks the advanced settings; otherwise they keep their saved value or default.
    #>
    param([hashtable]$Settings = @{}, [string]$Path = $global:MigrationDefaultSettingsPath, [switch]$Advanced, [string]$Section)
    Write-Host ""
    Write-Host "IT Glue -> Hudu migration setup" -ForegroundColor Cyan
    Write-Host "Answers are saved to $Path. Secrets are stored encrypted for this user and machine and never printed." -ForegroundColor DarkGray
    $shownSection = $null
    foreach ($def in Get-MigrationSettingsSchema) {
        if ($Section -and $def.Section -ne $Section) { continue }
        if ($def.AskWhen -and -not (& $def.AskWhen $Settings)) { continue }
        if ($def.Advanced -and -not $Advanced) {
            if (-not $Settings.ContainsKey($def.Name) -and $null -ne $def.Default) { $Settings[$def.Name] = $def.Default }
            continue
        }
        if ($def.Section -ne $shownSection) { $shownSection = $def.Section; Write-Host ""; Write-Host "-- $shownSection --" -ForegroundColor Yellow }
        $Settings[$def.Name] = Read-SettingFromUser -Def $def -Current $Settings[$def.Name]
    }
    if ([string]::IsNullOrWhiteSpace("$($Settings['MigrationLogs'])")) {
        $instance = "$($Settings['ITGURL'])" -replace '^https?://', ''
        $Settings['MigrationLogs'] = Join-Path (Join-Path $global:MigrationSettingsRoot $instance) 'MigrationLogs'
    }
    Write-Host ""
    Write-Host "Summary:" -ForegroundColor Cyan
    foreach ($def in Get-MigrationSettingsSchema) {
        if (-not $Settings.ContainsKey($def.Name)) { continue }
        $v = $Settings[$def.Name]
        $display = if ($def.Type -eq 'Secret') { if ($v) { '********' } else { '(none)' } } elseif ($v -is [array]) { $v -join ',' } else { "$v" }
        Write-Host ("  {0,-38} {1}" -f $def.Name, $display)
    }
    $ok = Read-Host "Save these settings? [Y/n]"
    if ($ok -and $ok -notmatch '^(y|yes)$') { throw "Setup cancelled; nothing was saved." }
    Save-MigrationSettingsFile -Settings $Settings -Path $Path
    Write-Host "Saved $Path" -ForegroundColor Green
    return $Settings
}
#endregion

#region Resolve
function Resolve-MigrationSettings {
    <#
    Returns the settings hashtable after applying the load order. Prompts (guided setup) for anything required that is
    missing, unless -NonInteractive, in which case it throws listing the missing settings.
    #>
    param(
        [string]$Path,
        [switch]$Setup,
        [switch]$Advanced,
        [switch]$NonInteractive
    )
    $settings = @{}
    $usedPath = $Path
    if (-not $usedPath) { $usedPath = $global:MigrationDefaultSettingsPath }
    if (Test-Path -LiteralPath $usedPath) {
        $fromFile = Read-MigrationSettingsFile -Path $usedPath
        foreach ($k in $fromFile.Keys) { if (-not $settings.ContainsKey($k) -or $null -eq $settings[$k]) { $settings[$k] = $fromFile[$k] } }
    }

    $schema = Get-MigrationSettingsSchema
    foreach ($def in $schema) {
        if ($settings.ContainsKey($def.Name)) { $settings[$def.Name] = ConvertTo-SettingValue -Def $def -Value $settings[$def.Name] }
    }

    $missing = @($schema | Where-Object { $_.Required -and (-not $_.AskWhen -or (& $_.AskWhen $settings)) -and [string]::IsNullOrWhiteSpace("$($settings[$_.Name])") })
    # Stored secrets that can't be decrypted here (other user/machine) count as missing.
    foreach ($s in @('HuduAPIKey', 'ITGKey')) {
        if ($settings[$s] -and -not (ConvertFrom-StoredSecret $settings[$s])) {
            Write-Warning "$s in the settings file can't be decrypted by this user/machine."
            $settings[$s] = $null
            $missing += ($schema | Where-Object Name -eq $s)
        }
    }
    if ($Setup -or $missing.Count -gt 0) {
        if ($NonInteractive -and -not $Setup) { throw "Missing required settings: $(($missing.Name | Select-Object -Unique) -join ', '). Run the script interactively once to complete setup." }
        $settings = Invoke-MigrationSetup -Settings $settings -Path $usedPath -Advanced:$Advanced
    }
    foreach ($def in $schema) { if (-not $settings.ContainsKey($def.Name) -and $null -ne $def.Default) { $settings[$def.Name] = $def.Default } }
    if ([string]::IsNullOrWhiteSpace("$($settings['MigrationLogs'])")) {
        $instance = "$($settings['ITGURL'])" -replace '^https?://', ''
        $settings['MigrationLogs'] = Join-Path (Join-Path $global:MigrationSettingsRoot $instance) 'MigrationLogs'
    }
    $settings['__SettingsPath'] = $usedPath
    return $settings
}

function Publish-MigrationSettings {
    # Session variables the existing helper scripts and functions read (names unchanged from the previous script).
    param([Parameter(Mandatory)][hashtable]$Settings)
    $published = @{}
    $set = { param($n, $v) Set-Variable -Name $n -Scope Global -Value $v; $published[$n] = $v }
    foreach ($def in Get-MigrationSettingsSchema) {
        if ($def.Type -eq 'Secret') { continue }
        foreach ($v in $def.Variables) { & $set $v $Settings[$def.Name] }
    }
    & $set 'HuduAPIKey' (ConvertFrom-StoredSecret $Settings['HuduAPIKey'])
    & $set 'ITGKey' (ConvertFrom-StoredSecret $Settings['ITGKey'])
    & $set 'ITGlueExportPath' $Settings['ITGLueExportPath']
    if ($true -eq $Settings['PlaceInternalDocsInInternalCompany']) { & $set 'GlobalKBFolder' $null }

    # Fixed names and defaults the stages and helpers expect.
    $defaults = [ordered]@{
        ConImportIcon = 'fas fa-users'; LocImportIcon = 'fas fa-building'; ConfigImportIcon = 'fas fa-sitemap'
        ConfigMigrationName = 'Configurations'; ConImportAssetLayoutName = 'People'; LocImportAssetLayoutName = 'Locations'
        LayoutIconBackGroundColor = '#6136ff'; LayoutIconForegroundColor = '#ffffff'
        ITGPrimaryLocationNames = @('Primary Address', 'Main', 'Head Office', 'Main Office'); HuduPrimaryLocationNames = @('Primary Address')
    }
    foreach ($k in $defaults.Keys) { & $set $k $(if ([string]::IsNullOrWhiteSpace("$($Settings[$k])")) { $defaults[$k] } else { $Settings[$k] }) }

    # $settings / $environmentSettings: what the helper scripts read ($settings.MigrationLogs etc.). Secrets stay encrypted.
    $copy = @{}
    foreach ($k in $Settings.Keys) { if ($k -notlike '__*') { $copy[$k] = $Settings[$k] } }
    Set-Variable -Name settings -Scope Global -Value $copy
    Set-Variable -Name environmentSettings -Scope Global -Value ([pscustomobject]$copy)
}
#endregion

#region Export checks
function Test-MigrationExport {
    <#
    Checks the IT Glue export: required CSVs, passwords.csv (needed for flexible assets and passwords), vaulted passwords.
    Publishes $VaultedPasswords, $vaultedCSVPath, $shouldRunVaultJob. Returns a result with Problems (blocking) and Warnings.
    #>
    param([Parameter(Mandatory)][hashtable]$Settings)
    $export = "$($Settings['ITGLueExportPath'])"
    $result = [pscustomobject]@{ Problems = [System.Collections.ArrayList]@(); Warnings = [System.Collections.ArrayList]@() }
    if (-not (Test-Path -LiteralPath $export)) { $null = $result.Problems.Add("Export folder not found: $export"); return $result }
    foreach ($f in @('organizations.csv')) { if (-not (Test-Path -LiteralPath (Join-Path $export $f))) { $null = $result.Problems.Add("$f is missing from $export") } }
    if ($true -eq $Settings['ImportArticles'] -and -not (Test-Path -LiteralPath (Join-Path $export 'documents.csv'))) { $null = $result.Problems.Add("documents.csv is missing (needed for articles)") }

    $passwordsCsv = Join-Path $export 'passwords.csv'
    $vaultedDir = Join-Path $export 'vaulted'
    $vaulted = @(); $shouldRunVault = $false
    $needsPasswords = ($true -eq $Settings['ImportPasswords'] -or $true -eq $Settings['ImportFlexibleAssets'])
    if (-not (Test-Path -LiteralPath $passwordsCsv)) {
        if ($needsPasswords) { $null = $result.Problems.Add("passwords.csv is missing. Re-export from IT Glue with passwords included (needed for flexible assets and passwords).") }
    } else {
        try {
            $rows = @(Import-Csv -LiteralPath $passwordsCsv -ErrorAction Stop)
            if ($rows.Count -gt 0 -and @($rows[0].PSObject.Properties.Name) -inotcontains 'password') {
                $null = $result.Warnings.Add("passwords.csv has no 'password' column; vaulted password detection skipped.")
            } else {
                $vaulted = @($rows | Where-Object { [string]::IsNullOrWhiteSpace($_.password) -or $_.password -ilike 'AES256GCM*' -or $_.password -ilike 'AES-256-GCM*' })
            }
        } catch { $null = $result.Warnings.Add("passwords.csv could not be read: $($_.Exception.Message)") }
        $vaultCsvs = if (Test-Path -LiteralPath $vaultedDir) { @(Get-ChildItem -LiteralPath $vaultedDir -Filter '*.csv' -File) } else { @() }
        if ($vaulted.Count -gt 0 -and $vaultCsvs.Count -eq 0) {
            $orgs = @($vaulted | ForEach-Object { $_.organization } | Where-Object { $_ } | Sort-Object -Unique)
            $null = $result.Warnings.Add("$($vaulted.Count) passwords from $($orgs.Count) organization(s) look vaulted. To fill them in, put the unvaulted CSV exports in $vaultedDir and run the Vault stage later.")
        }
        $shouldRunVault = ($vaulted.Count -gt 0 -and $vaultCsvs.Count -gt 0)
    }
    Set-Variable -Name VaultedPasswords -Scope Global -Value $vaulted
    Set-Variable -Name vaultedCSVPath -Scope Global -Value $vaultedDir
    Set-Variable -Name shouldRunVaultJob -Scope Global -Value $shouldRunVault
    return $result
}
#endregion
