# Repair / re-populate flexible assets whose population failed (e.g. fields missing on an existing Hudu layout).
#
# Use from the same PowerShell session the migration ran in (needs $AllFields, $MatchedLayouts, $MatchedCompanies,
# $MatchedContacts, $MatchedConfigurations, $MatchedLocations, $MatchedWebsites, $MatchedAssets in scope):
#
#   . .\Public\Repair-HuduAssetPopulation.ps1
#   $MissingAssets[0] | Repair-HuduAssetPopulation -DryRun     # shows missing fields + payload, writes nothing
#   $MissingAssets[0] | Repair-HuduAssetPopulation             # creates missing fields, populates the asset
#   $MissingAssets[0].HuduObject                               # now the populated Hudu asset
#
# Each input object is updated in place (HuduID, HuduObject, Imported), so the entry inside $MatchedAssets is fixed too
# when $MissingAssets holds references to those same objects.

if (-not (Get-Command -Name Sync-HuduLayoutFields -ErrorAction SilentlyContinue)) {
    . (Join-Path $PSScriptRoot 'Sync-HuduLayoutFields.ps1')
}

function Get-RepairPasswordIds {
    param($ITGValues)
    @(
        $ITGValues
        $ITGValues.values
    ) | ForEach-Object {
        if ($null -ne $_) {
            $candidate = if ($_.PSObject.Properties['id']) { $_.id }
                elseif ($_.PSObject.Properties['resource-id']) { $_.'resource-id' }
                elseif ($_.PSObject.Properties['resource_id']) { $_.'resource_id' }
                elseif ($_ -is [string] -or $_.GetType().IsValueType) { $_ }
                else { $null }
            if (-not [string]::IsNullOrWhiteSpace([string]$candidate)) { [string]$candidate }
        }
    } | Select-Object -Unique
}

function ConvertTo-RepairTagValue {
    # AssetTag field value: JSON array of {id,name} for linked items that exist in Hudu.
    param($LinkedItems)
    $links = @($LinkedItems | Where-Object { $_ } | ForEach-Object {
        $id = $_.HuduID ?? $_.id
        if (-not [string]::IsNullOrWhiteSpace([string]$id)) { [pscustomobject]@{ id = $id; name = ($_.Name ?? $_.name) } }
    })
    if ($links.Count -eq 0) { return $null }
    return ($links | ConvertTo-Json -Compress -AsArray | Out-String).Trim()
}

# IT Glue tag types that become Hudu relations later (Get-MissingRelations), and the Hudu type each one targets.
function Get-QueuedRelationTypeMap {
    @{
        'Documents'          = 'Article'
        'Passwords'          = 'AssetPassword'
        'Organizations'      = 'Company'
        'Checklists'         = 'Procedure'
        'ChecklistTemplates' = 'Procedure'
    }
}

function ConvertTo-QueuedTagRelations {
    # Queue entries in the shape Get-MissingRelations reads: @{ hudu_from_id; relation_type; itg_to_id }
    param([string]$SubType, [string[]]$Ids, $HuduAssetId)
    $type = (Get-QueuedRelationTypeMap)[$SubType]
    if (-not $type) { return }
    foreach ($i in @($Ids | Where-Object { $_ })) { @{ hudu_from_id = $HuduAssetId; relation_type = $type; itg_to_id = $i } }
}

function Get-AssetTagRelationQueue {
    <#
    Rebuilds the queued tag relations ($RelationsToCreate) from flexible assets that have a Hudu ID, using each asset's
    IT Glue tag traits and $AllFields. Makes no API calls. Assets without a Hudu ID are reported, not queued.
    #>
    param([Parameter(Mandatory)][array]$Assets)
    $queue = [System.Collections.ArrayList]@()
    $seen = [System.Collections.Generic.HashSet[string]]::new()
    $noHuduId = 0
    foreach ($a in @($Assets | Where-Object { $_ })) {
        if ("$($a.HuduID)" -notmatch '^\d+$' -or [int]$a.HuduID -le 0) { $noHuduId++; continue }
        $typeId = "$($a.ITGObject.attributes.'flexible-asset-type-id')"
        foreach ($trait in @($a.ITGObject.attributes.traits.PSObject.Properties)) {
            $field = $AllFields | Where-Object { "$($_.IGLayoutID)" -eq $typeId -and $_.ITGParsedName -eq $trait.Name -and $_.FieldType -eq 'Tag' } | Select-Object -First 1
            if (-not $field) { continue }
            $ids = @($trait.Value.values | ForEach-Object { "$($_.id)" } | Where-Object { $_ })
            foreach ($r in ConvertTo-QueuedTagRelations -SubType $field.FieldSubType -Ids $ids -HuduAssetId ([int]$a.HuduID)) {
                if ($seen.Add("$($r.hudu_from_id)|$($r.relation_type)|$($r.itg_to_id)")) { $null = $queue.Add($r) }
            }
        }
    }
    if ($noHuduId -gt 0) { Write-Host "$noHuduId asset(s) have no Hudu ID; their tag relations were not queued." -ForegroundColor Yellow }
    Write-Host "Rebuilt $($queue.Count) queued tag relation(s)." -ForegroundColor Green
    return ,$queue
}

function Get-RepairAssetPayload {
    # Builds the full field payload for one IT Glue flexible asset (same rules as the main script's populate loop).
    param([Parameter(Mandatory)]$UpdateAsset, [Parameter(Mandatory)][int]$HuduAssetId)

    $out = [pscustomobject]@{
        Fields          = [ordered]@{}
        Relations       = [System.Collections.ArrayList]@()
        WebsiteIds      = [System.Collections.ArrayList]@()
        AssetPasswords  = [System.Collections.ArrayList]@()
        ManualActions   = [System.Collections.ArrayList]@()
        Unmapped        = [System.Collections.ArrayList]@()
    }
    $itg = $UpdateAsset.ITGObject
    $typeId = "$($itg.attributes.'flexible-asset-type-id')"

    # Identity/date fields: also backfills older assets so later runs can match by IT Glue ID.
    $out.Fields['Imported From ITGlue'] = Get-Date -Format 'o'
    $out.Fields['ITGlue URL'] = $itg.attributes.'resource-url'
    $out.Fields['ITGlue ID'] = "$($itg.id)"
    $created = Get-CoercedDate $itg.attributes.'created-at'
    $updated = Get-CoercedDate $itg.attributes.'updated-at'
    if ($created) { $out.Fields['ITG Date Created'] = $created }
    if ($updated) { $out.Fields['ITG Date Last Updated'] = $updated }

    $passwordsRaw = $ITGPasswordsRaw
    if (-not $passwordsRaw -and $ITGLueExportPath -and (Test-Path (Join-Path $ITGLueExportPath 'passwords.csv'))) {
        $passwordsRaw = Import-Csv -Path (Join-Path $ITGLueExportPath 'passwords.csv')
    }

    foreach ($trait in @($itg.attributes.traits.PSObject.Properties)) {
        $ITGParsed = $trait.Name
        $ITGValues = $trait.Value
        $field = $AllFields | Where-Object { "$($_.IGLayoutID)" -eq $typeId -and $_.ITGParsedName -eq $ITGParsed } | Select-Object -First 1
        if (-not $field) { $null = $out.Unmapped.Add($ITGParsed); continue }
        $key = "$($field.HuduParsedName)"

        switch ($field.FieldType) {
            'Date' {
                $raw = ($ITGValues.values ?? $ITGValues) -as [string]
                $d = Get-CoercedDate -InputDate $raw -Cutoff '1000-01-01' -OutputFormat 'MM/DD/YYYY'
                if ($d) { $out.Fields[$key] = "$d" }
            }
            'Tag' {
                $ids = @($ITGValues.values | ForEach-Object { "$($_.id)" } | Where-Object { $_ })
                switch ($field.FieldSubType) {
                    'Contacts'          { $v = ConvertTo-RepairTagValue ($MatchedContacts | Where-Object { "$($_.ITGID)" -in $ids }); if ($v) { $out.Fields[$key] = $v } }
                    'Configurations'    { $v = ConvertTo-RepairTagValue ($MatchedConfigurations | Where-Object { "$($_.ITGID)" -in $ids }); if ($v) { $out.Fields[$key] = $v } }
                    'Locations'         { $v = ConvertTo-RepairTagValue ($MatchedLocations | Where-Object { "$($_.ITGID)" -in $ids }); if ($v) { $out.Fields[$key] = $v } }
                    'FlexibleAssetType' { $v = ConvertTo-RepairTagValue ($MatchedAssets | Where-Object { "$($_.ITGID)" -in $ids }); if ($v) { $out.Fields[$key] = $v } }
                    { $_ -in (Get-QueuedRelationTypeMap).Keys } {
                        foreach ($r in ConvertTo-QueuedTagRelations -SubType $field.FieldSubType -Ids $ids -HuduAssetId $HuduAssetId) { $null = $out.Relations.Add($r) }
                    }
                    'Domains'           { foreach ($w in @($MatchedWebsites | Where-Object { "$($_.ITGID)" -in $ids -and $_.HuduID })) { $null = $out.WebsiteIds.Add($w.HuduID) } }
                    default             { Write-Host "Tag type $($field.FieldSubType) on '$($field.FieldName)' is not supported; skipped." -ForegroundColor Yellow }
                }
            }
            'Password' {
                $set = $false
                foreach ($pwId in Get-RepairPasswordIds $ITGValues) {
                    $p = (Get-ITGluePasswords -id $pwId -include related_items).data
                    $value = ($passwordsRaw | Where-Object { $_.id -eq $p.id } | Select-Object -First 1).password
                    $status = 'Skipped'
                    if ($value -and -not $set) { $out.Fields[$key] = $value; $set = $true; $status = 'Into Asset' }
                    elseif ($value) { $status = 'Manual Review - Additional Embedded Password' }
                    if ($p) {
                        $null = $out.AssetPasswords.Add([pscustomobject]@{ Name = $p.attributes.name; ITGID = $p.id; HuduID = $HuduAssetId; Matched = $true; ITGObject = $p; Imported = $status })
                    }
                }
            }
            'Number' { $out.Fields[$key] = [string](Get-CastIfNumeric "$ITGValues") }
            'Upload' { }   # handled by Add-HuduAttachmentsViaAPI.ps1 during wrap-up
            default  { $out.Fields[$key] = [string]"$ITGValues" }
        }
    }

    # Drop empty values the same way the main loop does.
    foreach ($k in @($out.Fields.Keys)) {
        $v = $out.Fields[$k]
        if ($null -eq $v -or ($v -is [string] -and ([string]::IsNullOrWhiteSpace($v) -or $v.Trim() -in @('[]', '[,]', '[,,]', 'null')))) { $out.Fields.Remove($k) }
    }
    return $out
}

function Invoke-HuduAssetWrite {
    <#
    Shared write step (repair and the Assets stage): adds missing layout fields that have a definition, adds missing
    list values, drops fields still not on the layout, then updates (HuduAsset given) or creates the asset.
    Returns [pscustomobject]@{ Asset; Error; Dropped }.
    #>
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][int]$LayoutId,
        [Parameter(Mandatory)][int]$CompanyId,
        $HuduAsset,
        [Parameter(Mandatory)]$Payload,
        [array]$FieldSpecs = @()
    )
    $FieldSpecs = @($FieldSpecs | Where-Object { $_ })   # @($null) has one element; never pass that on
    if ($FieldSpecs.Count -gt 0) {
        $sync = Sync-HuduLayoutFields -LayoutId $LayoutId -DesiredFields $FieldSpecs
        if ($sync.Failed.Count) { Write-Host "Field creation failed: $($sync.Failed -join ', ') $($sync.Error)" -ForegroundColor Red }
    }
    $listSync = Sync-HuduListSelectValues -LayoutId $LayoutId -Values $Payload.Fields
    foreach ($f in $listSync.Failed) { Write-Host "List value could not be added: $f" -ForegroundColor Red }
    $liveKeys = Get-HuduLayoutFieldKeys -LayoutId $LayoutId -Refresh
    $dropped = [System.Collections.ArrayList]@()
    $fields = @(foreach ($e in $Payload.Fields.GetEnumerator()) {
        $label = ($e.Key -replace '_', ' ').Trim()
        if ($liveKeys.Contains((Get-HuduFieldKey $label))) { @{ $label = $e.Value } } else { $null = $dropped.Add($label); Write-Host "Dropping '$label' (not on layout)" -ForegroundColor Yellow }
    })
    $asset = $null; $err = $null
    try {
        if ($HuduAsset) { $asset = (Set-HuduAsset -asset_id $HuduAsset.id -name $Name -company_id $CompanyId -asset_layout_id $LayoutId -fields $fields -ErrorAction Stop).asset }
        else { $asset = (New-HuduAsset -name $Name -company_id $CompanyId -asset_layout_id $LayoutId -fields $fields -ErrorAction Stop).asset }
    } catch { $err = $_.Exception.Message }
    if (-not $asset -and -not $err) { $err = 'Hudu returned no asset (see the HuduAPI error log)' }
    return [pscustomobject]@{ Asset = $asset; Error = $err; Dropped = @($dropped) }
}

function Get-AssetFieldSpecsToCreate {
    # Payload fields missing on the layout that have a type definition in $AllFields (or are ITGlue meta fields).
    param([Parameter(Mandatory)][int]$LayoutId, [Parameter(Mandatory)]$Payload, [Parameter(Mandatory)][string]$ITGTypeId)
    $liveKeys = Get-HuduLayoutFieldKeys -LayoutId $LayoutId -Refresh
    $specsByKey = @{}
    foreach ($s in Get-MigrationLayoutFieldSpecs -ITGLayoutId $ITGTypeId -AllFields $AllFields) { $specsByKey[(Get-HuduFieldKey $s.label)] = $s }
    $missing = @($Payload.Fields.Keys | ForEach-Object { ($_ -replace '_', ' ').Trim() } | Where-Object { -not $liveKeys.Contains((Get-HuduFieldKey $_)) })
    return @($missing | ForEach-Object { $specsByKey[(Get-HuduFieldKey $_)] } | Where-Object { $_ })
}

function Repair-HuduAssetPopulation {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory, ValueFromPipeline)]$UpdateAsset,
        [switch]$DryRun
    )
    process {
        $itg = $UpdateAsset.ITGObject
        $name = $itg.attributes.name ?? $UpdateAsset.Name
        Write-Host "=== $name (ITG $($itg.id))" -ForegroundColor Cyan

        # 0. A HuduObject that belongs to a different asset (left over from a failed update) is discarded, so it can
        #    neither steer the layout/company below nor be mistaken for this asset afterwards.
        if ($UpdateAsset.HuduObject -and "$($UpdateAsset.HuduID)" -match '^\d+$' -and "$($UpdateAsset.HuduObject.id)" -ne "$($UpdateAsset.HuduID)") {
            Write-Host "HuduObject is asset $($UpdateAsset.HuduObject.id) but HuduID is $($UpdateAsset.HuduID); discarding the stale object." -ForegroundColor Yellow
            $UpdateAsset.HuduObject = $null
        }

        # Expected target from the migration logs (IT Glue type -> Hudu layout, IT Glue org -> Hudu company).
        $expectedLayoutId = ($MatchedLayouts | Where-Object { "$($_.ITGID)" -eq "$($itg.attributes.'flexible-asset-type-id')" } | Select-Object -First 1).HuduID
        $expectedCompanyId = ($MatchedCompanies | Where-Object { "$($_.ITGID)" -eq "$($itg.attributes.'organization-id')" } | Select-Object -First 1).HuduID

        # 1. Existing Hudu asset by HuduID. When found, its own layout and company are used, so an update never moves it.
        $huduAsset = $null
        if ("$($UpdateAsset.HuduID)" -match '^\d+$' -and [int]$UpdateAsset.HuduID -gt 0) {
            $huduAsset = Get-HuduAssets -Id ([int]$UpdateAsset.HuduID) | Select-Object -First 1
        }
        if ($huduAsset) {
            $layoutId = $huduAsset.asset_layout_id
            $companyId = $huduAsset.company_id
            if ($expectedLayoutId -and "$expectedLayoutId" -ne "$layoutId") {
                Write-Host "Hudu asset $($huduAsset.id) is in layout $layoutId; the migration log maps this IT Glue type to layout $expectedLayoutId. Updating it where it is." -ForegroundColor Yellow
            }
            if ($expectedCompanyId -and "$expectedCompanyId" -ne "$companyId") {
                Write-Host "Hudu asset $($huduAsset.id) is in company $companyId; the migration log maps this IT Glue org to company $expectedCompanyId. Updating it where it is." -ForegroundColor Yellow
            }
        } else {
            $layoutId = $UpdateAsset.HuduObject.asset_layout_id ?? $expectedLayoutId
            $companyId = $UpdateAsset.HuduObject.company_id ?? $expectedCompanyId
        }
        if (-not $layoutId -or -not $companyId) {
            Write-Host "Cannot resolve Hudu layout ($layoutId) or company ($companyId); skipped." -ForegroundColor Red
            return
        }
        $layoutId = [int]$layoutId; $companyId = [int]$companyId

        # 2. Not found by HuduID: by ITGlue ID field, else a single exact name match in the company/layout.
        if (-not $huduAsset) {
            $candidates = @(Get-HuduAssets -AssetLayoutId $layoutId -CompanyId $companyId)
            $huduAsset = $candidates | Where-Object { @($_.fields | Where-Object { (Get-HuduFieldKey $_.label) -eq 'itglue_id' -and "$($_.value)" -eq "$($itg.id)" }).Count -gt 0 } | Select-Object -First 1
            if (-not $huduAsset) {
                $byName = @($candidates | Where-Object { $_.name -eq $name })
                if ($byName.Count -eq 1) { $huduAsset = $byName[0] }
                elseif ($byName.Count -gt 1) {
                    Write-Host "$($byName.Count) Hudu assets named '$name' in this company/layout (ids: $($byName.id -join ', ')). Set `$obj.HuduID to the right one and re-run." -ForegroundColor Red
                    return
                }
            }
            if ($huduAsset) { Write-Host "Found existing Hudu asset $($huduAsset.id)" -ForegroundColor DarkGray }
        }

        # 3. Payload.
        $payload = Get-RepairAssetPayload -UpdateAsset $UpdateAsset -HuduAssetId ([int]($huduAsset.id ?? 0))
        $fieldNames = @($payload.Fields.Keys | ForEach-Object { ($_ -replace '_', ' ').Trim() })

        # 4. Fields missing on the layout, with the type IT Glue defines for them.
        $liveKeys = Get-HuduLayoutFieldKeys -LayoutId $layoutId -Refresh
        $missing = @($fieldNames | Where-Object { -not $liveKeys.Contains((Get-HuduFieldKey $_)) })
        $specsByKey = @{}
        foreach ($s in Get-MigrationLayoutFieldSpecs -ITGLayoutId "$($itg.attributes.'flexible-asset-type-id')" -AllFields $AllFields) { $specsByKey[(Get-HuduFieldKey $s.label)] = $s }
        $toCreate = @($missing | ForEach-Object { $specsByKey[(Get-HuduFieldKey $_)] } | Where-Object { $_ })
        $noSpec = @($missing | Where-Object { -not $specsByKey.ContainsKey((Get-HuduFieldKey $_)) })

        if ($DryRun) {
            Write-Host "Layout $layoutId, company $companyId, Hudu asset: $(if ($huduAsset) { $huduAsset.id } else { '<would create>' })"
            $huduApiModule = Get-Module HuduAPI | Select-Object -First 1
            Write-Host "HuduAPI loaded: $($huduApiModule.Version) from $($huduApiModule.Path)"
            $unknownTypes = @(Get-HuduFieldTypesUnknownToModule -Fields @((Get-HuduAssetLayouts -layoutid $layoutId).fields))
            if ($unknownTypes.Count -gt 0) { Write-Host "Layout has field type(s) the loaded HuduAPI can't re-send ($($unknownTypes -join ', ')); field creation would use a direct API call." -ForegroundColor DarkYellow }
            Write-Host "Fields to create on layout:" ; $toCreate | ForEach-Object { Write-Host "  + $($_.label) [$($_.field_type)]" -ForegroundColor Yellow }
            if ($noSpec.Count) { Write-Host "Missing with no definition (would be dropped): $($noSpec -join ', ')" -ForegroundColor Red }
            Write-Host "Payload:"; $payload.Fields.GetEnumerator() | ForEach-Object { Write-Host ("  {0} = {1}" -f $_.Key, $(if ("$($_.Value)".Length -gt 80) { "$($_.Value)".Substring(0, 80) + '...' } else { $_.Value })) }
            if ($payload.Unmapped.Count) { Write-Host "IT Glue traits with no field mapping: $($payload.Unmapped -join ', ')" -ForegroundColor Yellow }
            $listCheck = Sync-HuduListSelectValues -LayoutId $layoutId -Values $payload.Fields -WhatIf
            foreach ($a in $listCheck.Added) { Write-Host "  list value to add -> $a" -ForegroundColor Yellow }
            foreach ($f in $listCheck.Failed) { Write-Host "  list problem -> $f" -ForegroundColor Red }
            return [pscustomobject]@{ LayoutId = $layoutId; CompanyId = $companyId; HuduAssetId = $huduAsset.id; Create = $toCreate; NoDefinition = $noSpec; Payload = $payload }
        }

        # 4-5. Create missing fields and list values, then write.
        $write = Invoke-HuduAssetWrite -Name $name -LayoutId $layoutId -CompanyId $companyId -HuduAsset $huduAsset -Payload $payload -FieldSpecs $toCreate
        $result = $write.Asset; $err = $write.Error
        if (-not $result) {
            Write-Host "Write failed for '$name': $($err ?? 'Hudu returned no asset (see the HuduAPI error log)')" -ForegroundColor Red
            $UpdateAsset.Imported = 'Update-Failed'
            return
        }

        # 6. Record.
        $UpdateAsset.HuduID = $result.id
        $UpdateAsset.HuduObject = $result
        $UpdateAsset.Imported = 'Created-By-Script'

        foreach ($wid in $payload.WebsiteIds) {
            try { $null = New-HuduRelation -FromableType 'Asset' -ToableType 'Website' -FromableID $result.id -ToableID $wid } catch { Write-Host "Website relation $wid failed: $($_.Exception.Message)" -ForegroundColor Yellow }
        }
        foreach ($r in $payload.Relations) { $r.hudu_from_id = $result.id }
        foreach ($pair in @(@('RelationsToCreate', $payload.Relations), @('MatchedAssetPasswords', $payload.AssetPasswords))) {
            $list = Get-Variable -Name $pair[0] -Scope 1 -ValueOnly -ErrorAction SilentlyContinue
            if (-not $list -or $list.IsFixedSize) {
                $list = [System.Collections.ArrayList]@(@($list) | Where-Object { $_ })
                Set-Variable -Name $pair[0] -Scope 1 -Value $list
            }
            foreach ($item in $pair[1]) { $null = $list.Add($item) }
        }

        $written = @($result.fields | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_.value) }).Count
        Write-Host "Populated '$name' -> Hudu asset $($result.id) ($written non-empty fields). $($result.url)" -ForegroundColor Green
        return $UpdateAsset
    }
}
