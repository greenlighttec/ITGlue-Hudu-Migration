# Wrap-up stages. Most wrap existing helper scripts, which read the session variables kept current by
# Get-MigrationState / Save-MigrationState. Wrap-up stages continue the run when they fail.

function Invoke-LegacyMigrationScript {
    # Dot-sources a helper script in this function's scope, then publishes the listed variables it sets to the session.
    param([Parameter(Mandatory)][string]$Path, [string[]]$Publish = @())
    . $Path
    foreach ($n in $Publish) {
        $v = Get-Variable -Name $n -Scope 0 -ValueOnly -ErrorAction SilentlyContinue
        if ($null -ne $v) { Set-Variable -Name $n -Scope Global -Value $v }
    }
}

function Initialize-LegacyScriptState {
    # Loads every state the helper scripts may read into the session variables.
    foreach ($s in @('Companies', 'Locations', 'Websites', 'Configurations', 'Contacts', 'Layouts', 'LayoutFields', 'Assets', 'AssetPasswords', 'RelationsToCreate', 'Passwords')) { $null = Get-MigrationState -Name $s }
    $null = Get-MigrationState -Name Articles
}

function Invoke-StageJWTPreload {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $null = Get-MigrationState -Name Companies -Required
    Invoke-LegacyMigrationScript -Path (Join-Path $global:MigrationRoot 'Public/Preload-JWTOnlyItems.ps1') -Publish @('ITGlueRawChecklists', 'ITglueChecklists', 'preloadedPassFolders', 'MatchedPasswordFolders')
}

function Invoke-StageWrapUpLayouts {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    Initialize-LegacyScriptState
    # Only layouts this migration wrote to; layouts that were deliberately inactive in Hudu stay as they are.
    $ids = @(
        @($global:MatchedLayouts | ForEach-Object { $_.HuduID })
        @($global:MatchedLocations, $global:MatchedConfigurations, $global:MatchedContacts, $global:MatchedAssets) | ForEach-Object { $_ } | ForEach-Object { $_.HuduObject.asset_layout_id }
    ) | Where-Object { "$_" -match '^\d+$' -and [int]$_ -gt 0 } | ForEach-Object { [int]$_ } | Select-Object -Unique
    foreach ($id in $ids) { $null = Set-HuduAssetLayout -id $id -Active $true; Add-StageCount $Result Updated }
    # Monitoring only on websites the script created.
    if ($true -ne $Context.Settings['DisableWebsiteMonitoring']) {
        foreach ($w in @($global:MatchedWebsites | Where-Object { $_.Imported -eq 'Created-By-Script' -and (Get-HuduIdFromRecord $_) })) {
            $null = Set-HuduWebsite -id $w.HuduID -EnableDMARC 'true' -EnableDKIM 'true' -EnableSPF 'true' -DisableDNS 'false' -DisableSSL 'false' -DisableWhois 'false' -Paused 'false'
            Add-StageCount $Result Updated
        }
    }
}

function Invoke-StageAttachments {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    Initialize-LegacyScriptState
    Invoke-LegacyMigrationScript -Path (Join-Path $global:MigrationRoot 'Add-HuduAttachmentsViaAPI.ps1') -Publish @('MatchedUploadFields', 'UnresolvedUploadFields', 'AttachmentUrlMap')
    $global:replacedAttachmentURLs = Start-HuduAttachmentLinkReplacement
}

function Invoke-StageIPAM {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $configs = Get-MigrationState -Name Configurations -Required
    $global:MatchedInterfaces = Invoke-HuduConfigurationIPAMSync -MatchedConfigurations $configs
    $Result.Created = @($global:MatchedInterfaces).Count
}

function Invoke-StageFlags {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    Initialize-LegacyScriptState
    if (-not $global:ObjectFlagMap -or $global:ObjectFlagMap.Count -eq 0) {
        Invoke-LegacyMigrationScript -Path (Join-Path $global:MigrationRoot 'Public/Get-UserFlagPreferences.ps1') -Publish @('ObjectFlagMap', 'flagPasswordsByType')
    }
    Invoke-LegacyMigrationScript -Path (Join-Path $global:MigrationRoot 'Public/Add-HuduFlagsFlagtypes.ps1')
}

function Invoke-StageStandaloneAttachmentArticles {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    foreach ($a in @(Get-HuduArticles | Where-Object { $_.content -eq 'Empty Document in IT Glue Export - Please Check IT Glue' -and $_.name -ilike '*.*' })) {
        $null = Set-HuduArticle -id $a.id -content "Please see attached file, $($a.name)"
        Add-StageCount $Result Updated
    }
}

function Invoke-StagePasswordFolders {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    Initialize-LegacyScriptState
    Invoke-LegacyMigrationScript -Path (Join-Path $global:MigrationRoot 'Public/Process-PasswordFolders.ps1') -Publish @('MatchedPasswordFolders')
}

function Invoke-StageChecklists {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    Initialize-LegacyScriptState
    Invoke-LegacyMigrationScript -Path (Join-Path $global:MigrationRoot 'Public/Process-Checklists.ps1') -Publish @('MatchedChecklists')
}

function Invoke-StageRelations {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    Initialize-LegacyScriptState
    if (Get-Command -Name Set-HapiErrorsDirectory -ErrorAction SilentlyContinue) { try { Set-HapiErrorsDirectory -skipRetry $true } catch { } }
    try {
        Invoke-LegacyMigrationScript -Path (Join-Path $global:MigrationRoot 'Get-MissingRelations.ps1') -Publish @('NewRelationsCreated', 'AllRelationsToCreate')
    } finally {
        if (Get-Command -Name Set-HapiErrorsDirectory -ErrorAction SilentlyContinue) { try { Set-HapiErrorsDirectory -skipRetry $false } catch { } }
    }
    $Result.Created = @($global:NewRelationsCreated | Where-Object { $_ }).Count
}

function Invoke-StageArchiving {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    Initialize-LegacyScriptState
    $archive = { param($r) "$($r.ITGObject.attributes.archived)" -eq 'True' -and (Get-HuduIdFromRecord $r) }
    $done = @{}
    $done.passwords = @(foreach ($r in @($global:MatchedPasswords | Where-Object { & $archive $_ })) { Set-HuduPasswordArchive -id $r.HuduID -Archive $true })
    $done.configs   = @(foreach ($r in @($global:MatchedConfigurations | Where-Object { & $archive $_ })) { Set-HuduAssetArchive -Id $r.HuduID -CompanyId $r.HuduObject.company_id -Archive $true })
    $done.assets    = @(foreach ($r in @($global:MatchedAssets | Where-Object { & $archive $_ })) { Set-HuduAssetArchive -Id $r.HuduID -CompanyId $r.HuduObject.company_id -Archive $true })
    $docsCsv = Join-Path $Context.Settings['ITGLueExportPath'] 'documents.csv'
    $done.docs = @()
    if (Test-Path -LiteralPath $docsCsv) {
        $docs = @(Import-Csv -LiteralPath $docsCsv)
        if ($docs.Count -gt 0 -and @($docs[0].PSObject.Properties.Name) -contains 'archived') {
            $archivedIds = @($docs | Where-Object { "$($_.archived)" -notin @('No', 'no', 'false', 'False', '') } | ForEach-Object { "$($_.id)" })
            $done.docs = @(foreach ($a in @($global:MatchedArticles | Where-Object { "$($_.ITGID)" -in $archivedIds -and (Get-HuduIdFromRecord $_) })) { Set-HuduArticleArchive -id $a.HuduID -Archive $true -Confirm:$false })
        } else { Write-Warning "documents.csv has no 'archived' column; articles were not archived." }
    }
    foreach ($k in $done.Keys) {
        $done[$k] | ConvertTo-Json -Depth 20 | Out-File (Join-Path $Context.LogsPath "archived-$k.json")
        $Result.Updated += @($done[$k] | Where-Object { $_ }).Count
    }
    $global:ArchivedResults = $done
}

function Invoke-StageVault {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    Initialize-LegacyScriptState
    Invoke-LegacyMigrationScript -Path (Join-Path $global:MigrationRoot 'Un-Vault-Passwords.ps1') -Publish @('unvaultedMatches')
    $Result.Updated = @($global:unvaultedMatches | Where-Object { $_ }).Count
}

Register-MigrationStage -Number 15 -Name JWTPreload -Function Invoke-StageJWTPreload -Requires @('Companies') `
    -EnabledWhen { -not [string]::IsNullOrWhiteSpace($global:ItglueJWT) -and ($true -eq $args[0].Settings['importPasswordFolders'] -or $true -eq $args[0].Settings['importChecklists']) } `
    -ContinueOnFailure -Description 'Preload checklists / password folders while the IT Glue JWT is fresh'
Register-MigrationStage -Number 200 -Name WrapUpLayouts -Function Invoke-StageWrapUpLayouts -ContinueOnFailure -Description 'Activate migrated layouts; website monitoring for created websites'
Register-MigrationStage -Number 210 -Name Attachments -Function Invoke-StageAttachments -ContinueOnFailure -Description 'Upload attachments and upload fields; rewrite attachment links'
Register-MigrationStage -Number 220 -Name IPAM -Function Invoke-StageIPAM -EnabledSetting ImportConfigInterfaces -ContinueOnFailure -Description 'Configuration interfaces -> IPAM'
Register-MigrationStage -Number 230 -Name Flags -Function Invoke-StageFlags -EnabledSetting allowSettingFlagsAndTypes -ContinueOnFailure -Description 'Flags and flag types'
Register-MigrationStage -Number 240 -Name StandaloneAttachmentArticles -Function Invoke-StageStandaloneAttachmentArticles -EnabledSetting ImportArticles -ContinueOnFailure -Description 'Point attachment-only articles at their file'
Register-MigrationStage -Number 250 -Name PasswordFolders -Function Invoke-StagePasswordFolders -EnabledSetting importPasswordFolders -ContinueOnFailure -Description 'Password folders'
Register-MigrationStage -Number 260 -Name Checklists -Function Invoke-StageChecklists -EnabledSetting importChecklists -ContinueOnFailure -Description 'Checklists / checklist templates'
Register-MigrationStage -Number 270 -Name Relations -Function Invoke-StageRelations -ContinueOnFailure -Description 'Create relations'
Register-MigrationStage -Number 280 -Name Archiving -Function Invoke-StageArchiving -ContinueOnFailure -Description 'Archive items archived in IT Glue'
Register-MigrationStage -Number 290 -Name Vault -Function Invoke-StageVault -EnabledWhen { $true -eq $global:shouldRunVaultJob } -ContinueOnFailure -Description 'Fill vaulted passwords from unvaulted CSVs'
