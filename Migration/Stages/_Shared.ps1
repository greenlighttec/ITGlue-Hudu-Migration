# Helpers shared by stages: cached IT Glue fetches and company scope.

$global:ITGFetchCache = $global:ITGFetchCache ?? @{}

function Get-ITGItemsCached {
    <#
    Fetches all IT Glue items of a kind once per session (paged, 1000 per page) and caches them.
    -Refresh forces a new fetch.
    #>
    param(
        [Parameter(Mandatory)][ValidateSet('Organizations', 'Locations', 'Domains', 'Configurations', 'Contacts', 'Passwords', 'FlexibleAssetTypes')][string]$Kind,
        [switch]$Refresh
    )
    if (-not $Refresh -and $global:ITGFetchCache.ContainsKey($Kind)) { return ,$global:ITGFetchCache[$Kind] }
    $select = switch ($Kind) {
        'Organizations'      { { (Get-ITGlueOrganizations -page_size 1000 -page_number $i).data } }
        'Locations'          { { (Get-ITGlueLocations -page_size 1000 -page_number $i -include related_items).data } }
        'Domains'            { { (Get-ITGlueDomains -page_size 1000 -page_number $i).data } }
        'Configurations'     { { (Get-ITGlueConfigurations -page_size 1000 -page_number $i -include related_items).data } }
        'Contacts'           { { (Get-ITGlueContacts -page_size 1000 -page_number $i -include related_items).data } }
        'Passwords'          { { (Get-ITGluePasswords -page_size 1000 -page_number $i).data } }
        'FlexibleAssetTypes' { { (Get-ITGlueFlexibleAssetTypes -page_size 1000 -page_number $i -include related_items).data } }
    }
    Write-Host "Fetching $Kind from IT Glue" -ForegroundColor Green
    $MigrationName = $Kind
    $items = @(Import-ITGlueItems -ItemSelect $select | Where-Object { $_ })
    $global:ITGFetchCache[$Kind] = $items
    return ,$items
}

function Get-ITGFlexibleAssetsCached {
    param([Parameter(Mandatory)][string]$TypeId, [switch]$Refresh)
    $key = "FlexibleAssets:$TypeId"
    if (-not $Refresh -and $global:ITGFetchCache.ContainsKey($key)) { return ,$global:ITGFetchCache[$key] }
    $MigrationName = "flexible assets ($TypeId)"
    $select = { (Get-ITGlueFlexibleAssets -page_size 1000 -page_number $i -filter_flexible_asset_type_id $TypeId -include related_items).data }
    $items = @(Import-ITGlueItems -ItemSelect $select | Where-Object { $_ })
    $global:ITGFetchCache[$key] = $items
    return ,$items
}

function Get-MigrationScopeIds {
    # IT Glue organization IDs in scope, or $null when the migration is not scoped.
    param([Parameter(Mandatory)]$Context)
    if ($true -ne $Context.Settings['ScopedMigration']) { return $null }
    $ids = @($Context.Settings['ScopedCompanyITGIds'] | Where-Object { $_ } | ForEach-Object { "$_" })
    if ($ids.Count -eq 0 -and $global:ScopedCompanyIds) { $ids = @($global:ScopedCompanyIds | ForEach-Object { "$_" }) }
    if ($ids.Count -eq 0) { $ids = @((Get-MigrationState -Name Companies) | ForEach-Object { "$($_.ITGID)" }) }
    return $ids
}

function Select-InMigrationScope {
    # Scope (settings) then the run's -ITGIds / -CompanyITGIds filter.
    param(
        [Parameter(Mandatory)]$Context,
        [AllowNull()][array]$Items,
        [scriptblock]$CompanyIdOf = { $args[0].attributes.'organization-id' }
    )
    $out = @($Items | Where-Object { $_ })
    $scope = Get-MigrationScopeIds -Context $Context
    if ($null -ne $scope) { $out = @($out | Where-Object { "$(& $CompanyIdOf $_)" -in $scope }) }
    return (Select-MigrationItems -Context $Context -Items $out -CompanyIdOf $CompanyIdOf)
}

function Save-MigrationSetting {
    # Persists a value chosen during a run (e.g. interactive scope) into the settings file so later runs don't ask again.
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)][string]$Name, $Value)
    $Context.Settings[$Name] = $Value
    $path = $Context.Settings['__SettingsPath']
    if ($path -and (Test-Path -LiteralPath $path)) {
        $file = Read-MigrationSettingsFile -Path $path
        $file[$Name] = $Value
        Save-MigrationSettingsFile -Settings $file -Path $path
    }
}

function Test-MigrationCanPrompt {
    # NonInteractive only removes pauses between stages; questions a stage can't proceed without are still asked when a
    # person is at the console. -Unattended (scheduled/automated runs) never prompts.
    return ((-not $global:MigrationUnattended) -and [Environment]::UserInteractive)
}
