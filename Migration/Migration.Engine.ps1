# Matching engine for asset-backed items (Locations, Configurations, Contacts, flexible assets).
# Order: previous record's Hudu ID -> "ITGlue ID" field -> ID at the end of "ITGlue URL" -> exactly one unclaimed
# name+company match (then identity fields are written onto it) -> ambiguous (manual action) -> create.

$global:ITGlueIdentityFieldLabels = @('ITGlue ID', 'ITGlue URL', 'ITG Date Created', 'ITG Date Last Updated', 'Imported From ITGlue')

#region Identity and indexes
function Get-ITGIdFromUrl {
    param([AllowNull()][string]$Url)
    if ([string]::IsNullOrWhiteSpace($Url)) { return $null }
    $path = ($Url -split '\?')[0].TrimEnd('/')
    if ($path -match '/(\d+)$') { return $Matches[1] }
    return $null
}

function Get-HuduAssetFieldValue {
    param($Asset, [Parameter(Mandatory)][string]$Label)
    $key = Get-HuduFieldKey $Label
    $f = @($Asset.fields | Where-Object { (Get-HuduFieldKey "$($_.label)") -eq $key }) | Select-Object -First 1
    return $f.value
}

function New-HuduAssetIndex {
    param([AllowNull()][array]$Assets)
    $index = [pscustomobject]@{
        ByHuduId      = @{}
        ById          = @{}
        ByUrlId       = @{}
        ByNameCompany = @{}
    }
    foreach ($a in @($Assets | Where-Object { $_ })) {
        $index.ByHuduId["$($a.id)"] = $a
        $itgId = "$(Get-HuduAssetFieldValue -Asset $a -Label 'ITGlue ID')".Trim()
        if ($itgId -match '^\d+$' -and -not $index.ById.ContainsKey($itgId)) { $index.ById[$itgId] = $a }
        $urlId = Get-ITGIdFromUrl "$(Get-HuduAssetFieldValue -Asset $a -Label 'ITGlue URL')"
        if ($urlId -and -not $index.ByUrlId.ContainsKey($urlId)) { $index.ByUrlId[$urlId] = $a }
        $nk = ("{0}|{1}" -f "$($a.name)".Trim().ToLowerInvariant(), $a.company_id)
        if (-not $index.ByNameCompany.ContainsKey($nk)) { $index.ByNameCompany[$nk] = [System.Collections.ArrayList]@() }
        $null = $index.ByNameCompany[$nk].Add($a)
    }
    return $index
}

function Add-HuduAssetToIndex {
    param([Parameter(Mandatory)]$Index, [Parameter(Mandatory)]$Asset, [string]$ITGId)
    $Index.ByHuduId["$($Asset.id)"] = $Asset
    if ($ITGId) { $Index.ById["$ITGId"] = $Asset }
    $nk = ("{0}|{1}" -f "$($Asset.name)".Trim().ToLowerInvariant(), $Asset.company_id)
    if (-not $Index.ByNameCompany.ContainsKey($nk)) { $Index.ByNameCompany[$nk] = [System.Collections.ArrayList]@() }
    $null = $Index.ByNameCompany[$nk].Add($Asset)
}

function Find-HuduAssetMatch {
    <#
    Returns [pscustomobject]@{ Asset; MatchedBy; Candidates }. MatchedBy: Previous, ITGlueId, ITGlueUrl, Name, Ambiguous, None.
    $Claimed holds Hudu asset ids already matched to another IT Glue item in this run.
    #>
    param(
        [Parameter(Mandatory)]$Index,
        [Parameter(Mandatory)][string]$ITGId,
        [string]$Name,
        $CompanyId,
        $PreviousHuduId,
        [System.Collections.Generic.HashSet[string]]$Claimed
    )
    $claimed = $Claimed ?? [System.Collections.Generic.HashSet[string]]::new()
    if ("$PreviousHuduId" -match '^\d+$' -and $Index.ByHuduId.ContainsKey("$PreviousHuduId")) {
        return [pscustomobject]@{ Asset = $Index.ByHuduId["$PreviousHuduId"]; MatchedBy = 'Previous'; Candidates = @() }
    }
    if ($Index.ById.ContainsKey($ITGId)) { return [pscustomobject]@{ Asset = $Index.ById[$ITGId]; MatchedBy = 'ITGlueId'; Candidates = @() } }
    if ($Index.ByUrlId.ContainsKey($ITGId)) { return [pscustomobject]@{ Asset = $Index.ByUrlId[$ITGId]; MatchedBy = 'ITGlueUrl'; Candidates = @() } }
    if ($Name -and $null -ne $CompanyId -and "$CompanyId" -ne '') {
        $nk = ("{0}|{1}" -f $Name.Trim().ToLowerInvariant(), $CompanyId)
        $candidates = @($Index.ByNameCompany[$nk] | Where-Object { $_ } | Where-Object {
            -not $claimed.Contains("$($_.id)") -and
            [string]::IsNullOrWhiteSpace("$(Get-HuduAssetFieldValue -Asset $_ -Label 'ITGlue ID')") -and
            -not (Get-ITGIdFromUrl "$(Get-HuduAssetFieldValue -Asset $_ -Label 'ITGlue URL')")
        })
        if ($candidates.Count -eq 1) { return [pscustomobject]@{ Asset = $candidates[0]; MatchedBy = 'Name'; Candidates = $candidates } }
        if ($candidates.Count -gt 1) { return [pscustomobject]@{ Asset = $null; MatchedBy = 'Ambiguous'; Candidates = $candidates } }
    }
    return [pscustomobject]@{ Asset = $null; MatchedBy = 'None'; Candidates = @() }
}
#endregion

#region Field helpers
function Get-ITGlueIdentityFieldValues {
    param([Parameter(Mandatory)]$ITGObject)
    $values = [ordered]@{
        'ITGlue ID'             = "$($ITGObject.id)"
        'ITGlue URL'            = $ITGObject.attributes.'resource-url'
        'Imported From ITGlue'  = (Get-Date -Format 'o')
    }
    $created = Get-CoercedDate $ITGObject.attributes.'created-at'
    $updated = Get-CoercedDate $ITGObject.attributes.'updated-at'
    if ($created) { $values['ITG Date Created'] = $created }
    if ($updated) { $values['ITG Date Last Updated'] = $updated }
    return $values
}

function Select-FieldsPresentOnLayout {
    # Keeps only payload entries whose label exists on the layout; returns @{ Fields = array of @{label=value}; Dropped = names }.
    param([Parameter(Mandatory)][int]$LayoutId, [Parameter(Mandatory)][System.Collections.IDictionary]$Values)
    $keys = Get-HuduLayoutFieldKeys -LayoutId $LayoutId
    $fields = [System.Collections.ArrayList]@(); $dropped = [System.Collections.ArrayList]@()
    foreach ($k in @($Values.Keys)) {
        $label = ($k -replace '_', ' ').Trim()
        $v = $Values[$k]
        if ($null -eq $v -or ($v -is [string] -and ([string]::IsNullOrWhiteSpace($v) -or $v.Trim() -in @('[]', '[,]', '[,,]', 'null')))) { continue }
        if ($keys.Contains((Get-HuduFieldKey $label))) { $null = $fields.Add(@{ $label = $v }) } else { $null = $dropped.Add($label) }
    }
    return [pscustomobject]@{ Fields = @($fields); Dropped = @($dropped) }
}

function Set-HuduAssetFieldsMerged {
    <#
    Updates an existing asset with the given values while re-sending its current non-empty field values, so nothing
    the update doesn't mention is cleared. Returns the updated asset or $null.
    #>
    param([Parameter(Mandatory)]$Asset, [Parameter(Mandatory)][System.Collections.IDictionary]$Values)
    $merged = [ordered]@{}
    foreach ($f in @($Asset.fields)) {
        if ($null -ne $f.value -and "$($f.value)" -ne '') { $merged["$($f.label)"] = $f.value }
    }
    foreach ($k in $Values.Keys) {
        $label = ($k -replace '_', ' ').Trim()
        $existingKey = @($merged.Keys) | Where-Object { (Get-HuduFieldKey $_) -eq (Get-HuduFieldKey $label) } | Select-Object -First 1
        if ($existingKey) { $merged.Remove($existingKey) }
        $merged[$label] = $Values[$k]
    }
    $sel = Select-FieldsPresentOnLayout -LayoutId ([int]$Asset.asset_layout_id) -Values $merged
    try {
        return (Set-HuduAsset -asset_id $Asset.id -name $Asset.name -company_id $Asset.company_id -asset_layout_id $Asset.asset_layout_id -fields $sel.Fields -ErrorAction Stop).asset
    } catch { return $null }
}

function New-MigrationRecord {
    param($ITGObject, $Asset, [string]$Imported, [string]$MatchedBy)
    [pscustomobject]@{
        Name        = $ITGObject.attributes.name
        CompanyName = $ITGObject.attributes.'organization-name'
        ITGID       = $ITGObject.id
        HuduID      = if ($Asset) { $Asset.id } else { '' }
        Matched     = [bool]$Asset
        HuduObject  = if ($Asset) { $Asset } else { '' }
        ITGObject   = $ITGObject
        Imported    = $Imported
        MatchedBy   = $MatchedBy
    }
}

function Test-RecordNeedsRepair {
    param($Record)
    if (-not $Record) { return $true }
    if (-not (Get-HuduIdFromRecord $Record)) { return $true }
    return ("$($Record.Imported)" -in @('Update-Failed', 'Create-Failed', 'Preparation-Failed', 'First Pass'))
}
#endregion

#region Engine
function Sync-MigrationAssetItems {
    <#
    Matches/creates IT Glue items as assets in one Hudu layout and returns the records (one per IT Glue item processed).
    -FieldMap: scriptblock receiving the IT Glue object as $args[0], returning an ordered hashtable label -> value.
    -LayoutFields: layout field definitions used when the layout is created and appended (never removed) when it exists.
    #>
    param(
        [Parameter(Mandatory)]$Context,
        [Parameter(Mandatory)]$Result,
        [Parameter(Mandatory)][string]$MigrationName,
        [Parameter(Mandatory)][string]$LayoutName,
        [string]$LayoutIcon = 'fas fa-circle',
        [array]$LayoutFields = @(),
        [Parameter(Mandatory)][scriptblock]$FieldMap,
        [AllowNull()][array]$ITGItems,
        [AllowNull()][array]$PreviousRecords,
        [bool]$ImportEnabled = $true,
        [bool]$IncludeIdentityFields = $true
    )
    $items = @($ITGItems | Where-Object { $_ })
    $previousById = @{}
    foreach ($r in @($PreviousRecords | Where-Object { $_ })) { $previousById["$($r.ITGID)"] = $r }
    if ($Context.Mode -eq 'Repair') {
        $items = @($items | Where-Object { Test-RecordNeedsRepair $previousById["$($_.id)"] })
        Write-Host "$MigrationName repair: $($items.Count) item(s) to retry." -ForegroundColor Cyan
    }
    if ($items.Count -eq 0) { Write-Host "$MigrationName`: nothing to process." -ForegroundColor DarkGray; return ,@() }

    $companies = Get-ITGCompanyLookup
    $identitySpecs = @()
    if ($IncludeIdentityFields) {
        $identitySpecs = @(
            @{ label = 'ITGlue ID'; field_type = 'Text'; show_in_list = 'false'; position = 502 }
            @{ label = 'ITGlue URL'; field_type = 'Text'; show_in_list = 'false'; position = 501 }
        )
    }
    $dateSpecs = @(
        @{ label = 'ITG Date Created'; field_type = 'Date'; show_in_list = 'true'; position = 498 }
        @{ label = 'ITG Date Last Updated'; field_type = 'Date'; show_in_list = 'true'; position = 499 }
    )
    $allSpecs = @($LayoutFields) + @($dateSpecs | Where-Object { $d = $_; -not ($LayoutFields | Where-Object { (Get-HuduFieldKey $_.label) -eq (Get-HuduFieldKey $d.label) }) }) + $identitySpecs

    # Layout: create when missing (only if there is something to create), else append missing fields.
    $layout = Get-HuduAssetLayouts -name $LayoutName | Select-Object -First 1
    if (-not $layout) {
        if (-not $ImportEnabled) { Write-Host "$MigrationName`: layout '$LayoutName' does not exist and import is disabled; nothing matched." -ForegroundColor Yellow; return ,@() }
        Write-Host "Creating layout '$LayoutName'" -ForegroundColor Cyan
        $null = New-HuduAssetLayout -name $LayoutName -icon $LayoutIcon -color "$LayoutIconBackGroundColor" -icon_color "$LayoutIconForegroundColor" -include_passwords $true -include_photos $true -include_comments $true -include_files $true -fields @($allSpecs | ForEach-Object { $_.Clone() })
        $layout = Get-HuduAssetLayouts -name $LayoutName | Select-Object -First 1
        if (-not $layout) { throw "Layout '$LayoutName' could not be created." }
        $null = Set-HuduAssetLayout -id $layout.id -Active $true
        $null = Get-HuduLayoutFieldKeys -LayoutId $layout.id -Refresh
    } elseif ($ImportEnabled) {
        # A layout this migration hasn't used yet counts as a collision unless the policy is Merge (same rule as the old pre-flight check).
        $usedBefore = @($PreviousRecords | Where-Object { (Get-HuduIdFromRecord $_) -and "$($_.HuduObject.asset_layout_id)" -eq "$($layout.id)" }).Count -gt 0
        if (-not $usedBefore -and "$($Context.Settings['LayoutCollisionPolicy'])" -ne 'Merge') {
            throw "Hudu layout '$LayoutName' (id $($layout.id)) already exists and this migration has not used it yet. Rename it in Hudu, or choose Merge in the menu: Change settings > Naming (existing assets are matched by IT Glue ID / name, fields are only added)."
        }
        $sync = Sync-HuduLayoutFields -LayoutId ([int]$layout.id) -DesiredFields @($allSpecs | ForEach-Object { $_.Clone() })
        foreach ($f in $sync.Failed) { Add-MigrationManualAction -Type "$MigrationName layout field" -Name $LayoutName -Field $f -Notes "Field could not be added: $($sync.Error)" -Action 'Add the field to the layout manually' -Result $Result }
    }

    $index = New-HuduAssetIndex -Assets @(Get-HuduAssets -AssetLayoutId $layout.id)
    $claimed = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($r in $PreviousRecords) { $hid = Get-HuduIdFromRecord $r; if ($hid -and "$($r.ITGID)" -notin @($items.id | ForEach-Object { "$_" })) { $null = $claimed.Add("$hid") } }

    $records = [System.Collections.ArrayList]@()
    $total = $items.Count; $i = 0
    foreach ($itg in $items) {
        $i++
        $company = $companies["$($itg.attributes.'organization-id')"]
        $companyHuduId = Get-HuduIdFromRecord $company
        if (-not $companyHuduId) {
            Add-StageCount $Result Skipped
            $null = $records.Add((New-MigrationRecord -ITGObject $itg -Asset $null -Imported 'Skipped-No-Company' -MatchedBy 'None'))
            continue
        }
        $prev = $previousById["$($itg.id)"]
        $match = Find-HuduAssetMatch -Index $index -ITGId "$($itg.id)" -Name $itg.attributes.name -CompanyId $companyHuduId -PreviousHuduId (Get-HuduIdFromRecord $prev) -Claimed $claimed

        if ($match.MatchedBy -eq 'Ambiguous') {
            Add-StageCount $Result Skipped
            Add-MigrationManualAction -Type "$MigrationName - ambiguous match" -Name $itg.attributes.name -Company $itg.attributes.'organization-name' `
                -Notes "$($match.Candidates.Count) Hudu assets with this name in the company: $(@($match.Candidates.id) -join ', ')" -Action 'Put the IT Glue ID in the right asset''s "ITGlue ID" field, then re-run this stage' `
                -ITGUrl $itg.attributes.'resource-url' -Result $Result
            $null = $records.Add((New-MigrationRecord -ITGObject $itg -Asset $null -Imported 'Ambiguous' -MatchedBy 'Ambiguous'))
            continue
        }

        if ($match.Asset) {
            $null = $claimed.Add("$($match.Asset.id)")
            $asset = $match.Asset
            $imported = if ($prev -and $prev.Imported -and -not (Test-RecordNeedsRepair $prev)) { $prev.Imported } else { 'Pre-Existing' }
            if ($ImportEnabled -and ($match.MatchedBy -eq 'Name' -or ($Context.Mode -eq 'Repair'))) {
                # Repair re-writes the full content; a name match only gets the identity fields so later runs match by ID.
                $values = if ($Context.Mode -eq 'Repair') { (& $FieldMap $itg) } else { [ordered]@{} }
                foreach ($kv in (Get-ITGlueIdentityFieldValues -ITGObject $itg).GetEnumerator()) { $values[$kv.Key] = $kv.Value }
                $null = Sync-HuduListSelectValues -LayoutId ([int]$layout.id) -Values $values
                $updated = Set-HuduAssetFieldsMerged -Asset $asset -Values $values
                if ($updated) { $asset = $updated; Add-StageCount $Result Updated; if ($Context.Mode -eq 'Repair') { $imported = 'Created-By-Script' } }
                else { Add-StageCount $Result Failed; $imported = 'Update-Failed' }
            } else { Add-StageCount $Result Matched }
            $null = $records.Add((New-MigrationRecord -ITGObject $itg -Asset $asset -Imported $imported -MatchedBy $match.MatchedBy))
            continue
        }

        if (-not $ImportEnabled) {
            Add-StageCount $Result Skipped
            $null = $records.Add((New-MigrationRecord -ITGObject $itg -Asset $null -Imported 'Not-Migrated' -MatchedBy 'None'))
            continue
        }

        # Create.
        $values = & $FieldMap $itg
        foreach ($kv in (Get-ITGlueIdentityFieldValues -ITGObject $itg).GetEnumerator()) { if (-not $values.Contains($kv.Key)) { $values[$kv.Key] = $kv.Value } }
        $null = Sync-HuduListSelectValues -LayoutId ([int]$layout.id) -Values $values
        $sel = Select-FieldsPresentOnLayout -LayoutId ([int]$layout.id) -Values $values
        $new = $null; $err = $null
        try { $new = (New-HuduAsset -name $itg.attributes.name -company_id $companyHuduId -asset_layout_id $layout.id -fields $sel.Fields -ErrorAction Stop).asset } catch { $err = $_.Exception.Message }
        if (-not $new -or -not $new.id) {
            Add-StageCount $Result Failed
            Add-MigrationManualAction -Type "$MigrationName - create failed" -Name $itg.attributes.name -Company $itg.attributes.'organization-name' -Notes ($err ?? 'Hudu returned no asset (see the HuduAPI error log)') -Action 'Fix the cause and use menu option 3 (Fix failed items)' -ITGUrl $itg.attributes.'resource-url' -Result $Result
            $null = $records.Add((New-MigrationRecord -ITGObject $itg -Asset $null -Imported 'Create-Failed' -MatchedBy 'None'))
            continue
        }
        if ($true -eq $itg.attributes.archived) {
            try { $null = Set-HuduAssetArchive -Id $new.id -CompanyId $new.company_id -Archive $true } catch { }
        }
        Add-HuduAssetToIndex -Index $index -Asset $new -ITGId "$($itg.id)"
        $null = $claimed.Add("$($new.id)")
        Add-StageCount $Result Created
        $null = $records.Add((New-MigrationRecord -ITGObject $itg -Asset $new -Imported 'Created-By-Script' -MatchedBy 'Created'))
        if ($i % 50 -eq 0) { Write-Host "  $MigrationName`: $i / $total" -ForegroundColor DarkGray }
    }
    return ,@($records)
}
#endregion
