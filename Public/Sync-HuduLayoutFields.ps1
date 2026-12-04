# Additive asset layout field sync.
# Ensures the fields a migration writes to exist on a Hudu asset layout before assets are created/updated.
# Never removes or modifies existing fields; only appends missing ones at the next free position.

$script:HuduLayoutFieldKeyCache = $script:HuduLayoutFieldKeyCache ?? @{}

function Get-HuduFieldKey {
    param([AllowNull()][string]$Label)
    if ([string]::IsNullOrWhiteSpace($Label)) { return $null }
    return (($Label.Trim().ToLowerInvariant()) -replace '[\s_]+', '_')
}

function Get-ITGlueMetaLayoutFields {
    # Same definitions as the fields added to newly created flexible asset layouts.
    return @(
        @{ label = 'ITG Date Created';      field_type = 'Date'; show_in_list = 'true';  position = 498 },
        @{ label = 'ITG Date Last Updated'; field_type = 'Date'; show_in_list = 'true';  position = 499 },
        @{ label = 'Imported from ITGlue';  field_type = 'Date'; show_in_list = 'false'; position = 500 },
        @{ label = 'ITGlue URL';            field_type = 'Text'; show_in_list = 'false'; position = 501 },
        @{ label = 'ITGlue ID';             field_type = 'Text'; show_in_list = 'false'; position = 502 }
    )
}

function ConvertTo-HuduLayoutFieldHashtable {
    # Existing layout field (PSCustomObject from the API) -> hashtable that Set-HuduAssetLayout accepts.
    # Mirrors HuduAPI's Set-HuduAssetLayoutField conversion so existing fields (with their ids) are re-sent unchanged.
    param([Parameter(Mandatory)]$Field)
    $ht = @{}
    foreach ($p in $Field.PSObject.Properties) {
        if ($null -ne $p.Value -and $p.Value -ne "") { $ht[$p.Name] = $p.Value }
    }
    return $ht
}

function Get-HuduLayoutFieldKeys {
    param(
        [Parameter(Mandatory)][int]$LayoutId,
        [switch]$Refresh
    )
    if ($null -eq $script:HuduLayoutFieldKeyCache) { $script:HuduLayoutFieldKeyCache = @{} }
    if (-not $Refresh -and $script:HuduLayoutFieldKeyCache.ContainsKey($LayoutId)) {
        return $script:HuduLayoutFieldKeyCache[$LayoutId]
    }
    $layout = Get-HuduAssetLayouts -layoutid $LayoutId
    $keys = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($f in @($layout.fields)) {
        $k = Get-HuduFieldKey $f.label
        if ($k) { $null = $keys.Add($k) }
    }
    $script:HuduLayoutFieldKeyCache[$LayoutId] = $keys
    return $keys
}

function Get-HuduFieldTypesUnknownToModule {
    # Field types present on a layout that the loaded HuduAPI's Set-HuduAssetLayout has no case for (it throws on those).
    param([AllowNull()][array]$Fields)
    $cmd = Get-Command -Name Set-HuduAssetLayout -ErrorAction SilentlyContinue
    if (-not $cmd -or -not $cmd.ScriptBlock) { return @() }
    $definition = $cmd.ScriptBlock.ToString().ToLowerInvariant()
    @($Fields | Where-Object { $_ } | ForEach-Object { ("$($_.field_type)" -replace ' ', '').ToLowerInvariant() } |
        Where-Object { $_ -and -not $definition.Contains("'$_'") } | Select-Object -Unique)
}

function Invoke-HuduLayoutFieldsDirectPut {
    # PUT /api/v1/asset_layouts/{id} with the layout as returned by the API and the given field list, the same body
    # Set-HuduAssetLayout builds, but without its field-type switch. Uses the key/URL already set in HuduAPI.
    param(
        [Parameter(Mandatory)]$Layout,
        [Parameter(Mandatory)][array]$Fields
    )
    $boolKeys = @('show_in_list', 'required', 'expiration')
    $sendFields = foreach ($f in $Fields) {
        $copy = @{}
        foreach ($k in @($f.Keys)) {
            $v = $f[$k]
            if ($k -in $boolKeys -and $v -is [string]) { $v = [System.Convert]::ToBoolean($v) }
            $copy[$k] = $v
        }
        $copy
    }
    $body = [ordered]@{ asset_layout = ($Layout | Select-Object -Property * -ExcludeProperty fields) }
    $body.asset_layout | Add-Member -NotePropertyName fields -NotePropertyValue @($sendFields) -Force
    $json = $body | ConvertTo-Json -Depth 10

    $apiKey = (New-Object PSCredential 'user', (Get-HuduApiKey)).GetNetworkCredential().Password
    $uri = '{0}/api/v1/asset_layouts/{1}' -f (Get-HuduBaseURL).TrimEnd('/'), $Layout.id
    $null = Invoke-RestMethod -Method Put -Uri $uri -Headers @{ 'x-api-key' = $apiKey } -ContentType 'application/json; charset=utf-8' -Body $json -ErrorAction Stop
}

function Sync-HuduLayoutFields {
    <#
    Appends any DesiredFields (hashtables with at least label + field_type) whose label is not already on the layout.
    Existing fields are re-sent as-is (with ids). New fields keep their requested position when it is free,
    otherwise get max(position)+1. Added fields are never marked required (existing assets would not satisfy it).
    Returns [pscustomobject]@{ LayoutId; Added; Failed; TypeMismatches; Error }
    #>
    param(
        [Parameter(Mandatory)][int]$LayoutId,
        [Parameter(Mandatory)][AllowEmptyCollection()][array]$DesiredFields,
        # Keep the requested "required" flag (layouts created in this run have no existing assets to violate it).
        [switch]$KeepRequired
    )

    $result = [pscustomobject]@{ LayoutId = $LayoutId; Added = @(); Failed = @(); TypeMismatches = @(); Error = $null }

    $layout = Get-HuduAssetLayouts -layoutid $LayoutId
    if (-not $layout) {
        $result.Error = "Layout $LayoutId not found"
        return $result
    }

    $existingByKey = @{}
    $usedPositions = [System.Collections.Generic.HashSet[int]]::new()
    $maxPosition = 0
    foreach ($f in @($layout.fields)) {
        $k = Get-HuduFieldKey $f.label
        if ($k) { $existingByKey[$k] = $f }
        if ($null -ne $f.position) {
            $pos = [int]$f.position
            $null = $usedPositions.Add($pos)
            if ($pos -gt $maxPosition) { $maxPosition = $pos }
        }
    }

    $toAdd = [System.Collections.ArrayList]@()
    $seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($desired in @($DesiredFields | Where-Object { $_ })) {
        $k = Get-HuduFieldKey $desired.label
        if (-not $k -or -not $seen.Add($k)) { continue }

        if ($existingByKey.ContainsKey($k)) {
            $existingType = "$($existingByKey[$k].field_type)"
            if ($desired.field_type -and $existingType -and $existingType -ine "$($desired.field_type)") {
                $result.TypeMismatches += [pscustomobject]@{ Label = $desired.label; ExistingType = $existingType; IncomingType = $desired.field_type }
            }
            continue
        }

        $new = $desired.Clone()
        $new.Remove('id')
        if (-not $KeepRequired) { $new['required'] = $false }
        $requested = if ($null -ne $new.position -and "$($new.position)" -match '^\d+$') { [int]$new.position } else { $null }
        if ($null -eq $requested -or $usedPositions.Contains($requested)) {
            $maxPosition++
            $requested = $maxPosition
        } elseif ($requested -gt $maxPosition) {
            $maxPosition = $requested
        }
        $null = $usedPositions.Add($requested)
        $new['position'] = $requested
        $null = $toAdd.Add($new)
    }

    if ($toAdd.Count -eq 0) {
        $null = Get-HuduLayoutFieldKeys -LayoutId $LayoutId -Refresh
        return $result
    }

    $allFields = @(@($layout.fields) | ForEach-Object { ConvertTo-HuduLayoutFieldHashtable -Field $_ }) + @($toAdd)
    Write-Host "Adding $($toAdd.Count) missing field(s) to Hudu layout '$($layout.name)' ($LayoutId): $(($toAdd | ForEach-Object { $_.label }) -join ', ')" -ForegroundColor Yellow

    $unsupportedTypes = @(Get-HuduFieldTypesUnknownToModule -Fields @($layout.fields))
    try {
        if ($unsupportedTypes.Count -gt 0) {
            # The loaded HuduAPI's Set-HuduAssetLayout throws on these existing field types (e.g. InstructionBlock/Divider
            # in versions before they were added), so send the layout update directly instead.
            Write-Host "Loaded HuduAPI does not know field type(s) $($unsupportedTypes -join ', ') on this layout; updating it with a direct API call." -ForegroundColor DarkYellow
            Invoke-HuduLayoutFieldsDirectPut -Layout $layout -Fields $allFields
        } else {
            $null = Set-HuduAssetLayout -id $layout.id -name $layout.name -icon $layout.icon -color $layout.color -icon_color $layout.icon_color `
                -include_passwords $layout.include_passwords -include_photos $layout.include_photos `
                -include_comments $layout.include_comments -include_files $layout.include_files -fields $allFields
        }
    } catch {
        $result.Error = $_.Exception.Message
    }

    # Invoke-HuduRequest returns $null instead of throwing on API errors, so verify against the live layout.
    $liveKeys = Get-HuduLayoutFieldKeys -LayoutId $LayoutId -Refresh
    foreach ($added in $toAdd) {
        if ($liveKeys.Contains((Get-HuduFieldKey $added.label))) { $result.Added += $added.label } else { $result.Failed += $added.label }
    }
    if ($result.Failed.Count -gt 0) {
        Write-Host "Could not add field(s) to layout '$($layout.name)': $($result.Failed -join ', ') $($result.Error)" -ForegroundColor Red
    }
    foreach ($mm in $result.TypeMismatches) {
        Write-Host "Layout '$($layout.name)' field '$($mm.Label)' exists as $($mm.ExistingType); IT Glue field is $($mm.IncomingType). Existing field kept." -ForegroundColor Yellow
    }
    return $result
}

function Get-MigrationLayoutFieldSpecs {
    # Desired Hudu field definitions for one layout: ITGlue meta fields + supported IT Glue fields from $AllFields.
    # Select the $AllFields entries by Hudu layout id, or by IT Glue flexible asset type id (-ITGLayoutId).
    param(
        [int]$HuduLayoutId,
        [string]$ITGLayoutId,
        [AllowNull()][array]$AllFields
    )
    $specs = [System.Collections.ArrayList]@()
    foreach ($m in Get-ITGlueMetaLayoutFields) { $null = $specs.Add($m) }
    $selected = if ($ITGLayoutId) {
        @($AllFields | Where-Object { $_ -and "$($_.IGLayoutID)" -eq "$ITGLayoutId" -and $true -eq $_.Supported })
    } else {
        @($AllFields | Where-Object { $_ -and "$($_.HuduLayoutID)" -eq "$HuduLayoutId" -and $true -eq $_.Supported })
    }
    foreach ($f in $selected) {
        $lf = $f.HuduLayoutField
        if ($null -eq $lf) { continue }
        $ht = @{}
        if ($lf -is [hashtable]) { $ht = $lf.Clone() } else { foreach ($p in $lf.PSObject.Properties) { $ht[$p.Name] = $p.Value } }
        if (-not $ht.label) { $ht.label = $f.FieldName }
        if (-not $ht.field_type) { continue }
        $null = $specs.Add($ht)
    }
    return @($specs)
}

function Confirm-HuduAssetFieldsOnLayout {
    # In-loop guard: given the field names about to be written, add any the layout lacks.
    # Returns the field names that are still missing after the attempt (caller drops them from the payload).
    param(
        [Parameter(Mandatory)][int]$HuduLayoutId,
        [Parameter(Mandatory)][AllowEmptyCollection()][string[]]$FieldNames,
        [AllowNull()][array]$AllFields
    )
    $keys = Get-HuduLayoutFieldKeys -LayoutId $HuduLayoutId
    $missing = @($FieldNames | Where-Object { -not $keys.Contains((Get-HuduFieldKey $_)) })
    if ($missing.Count -eq 0) { return @() }

    $specsByKey = @{}
    foreach ($s in Get-MigrationLayoutFieldSpecs -HuduLayoutId $HuduLayoutId -AllFields $AllFields) { $specsByKey[(Get-HuduFieldKey $s.label)] = $s }
    # Only create fields whose type is known; a guessed type (e.g. Text for a tag field) would store the wrong data.
    $desired = @(foreach ($name in $missing) {
        $spec = $specsByKey[(Get-HuduFieldKey $name)]
        if ($spec) { $spec } else { Write-Host "No field definition for '$name'; it will not be created." -ForegroundColor Yellow }
    })
    if ($desired.Count -gt 0) { $null = Sync-HuduLayoutFields -LayoutId $HuduLayoutId -DesiredFields $desired }

    $keys = Get-HuduLayoutFieldKeys -LayoutId $HuduLayoutId
    return @($FieldNames | Where-Object { -not $keys.Contains((Get-HuduFieldKey $_)) })
}

function Get-HuduListObject {
    # Get-HuduLists -Id returns the raw API response; depending on version it is the list or { list = ... }.
    param([Parameter(Mandatory)][int]$ListId)
    $resp = Get-HuduLists -Id $ListId
    if ($null -eq $resp) { return $null }
    if ($resp.PSObject.Properties['list']) { return $resp.list }
    return $resp
}

function Sync-HuduListSelectValues {
    <#
    For every ListSelect field on the layout that the payload writes to: values already in the list (ignoring case and
    surrounding spaces) are rewritten to the list's own spelling; values missing from the list are added to it.
    Existing list items are never changed or removed. $Values maps field label/key -> value and is updated in place.
    Returns [pscustomobject]@{ Added = @(); Failed = @(); Normalized = @() }   (each entry: "Label: value")
    With -WhatIf nothing is written; Added lists what would be added.
    #>
    param(
        [Parameter(Mandatory)][int]$LayoutId,
        [Parameter(Mandatory)][System.Collections.IDictionary]$Values,
        [switch]$WhatIf
    )
    $result = [pscustomobject]@{ Added = @(); Failed = @(); Normalized = @() }
    $layout = Get-HuduAssetLayouts -layoutid $LayoutId
    $listFields = @($layout.fields | Where-Object { "$($_.field_type)" -ieq 'ListSelect' -and $_.list_id })
    if ($listFields.Count -eq 0) { return $result }

    $keyToValueKey = @{}
    foreach ($k in @($Values.Keys)) { $keyToValueKey[(Get-HuduFieldKey ($k -replace '_', ' '))] = $k }

    foreach ($lf in $listFields) {
        $valueKey = $keyToValueKey[(Get-HuduFieldKey $lf.label)]
        if (-not $valueKey) { continue }
        $value = "$($Values[$valueKey])".Trim()
        if ([string]::IsNullOrWhiteSpace($value)) { continue }

        $list = Get-HuduListObject -ListId ([int]$lf.list_id)
        if (-not $list) { $result.Failed += "$($lf.label): list $($lf.list_id) not found"; continue }
        $existing = @($list.list_items | Where-Object { $_ } | ForEach-Object { "$($_.name)" })
        $match = $existing | Where-Object { $_.Trim() -ieq $value } | Select-Object -First 1
        if ($match) {
            if ($match -cne "$($Values[$valueKey])") { $Values[$valueKey] = $match; $result.Normalized += "$($lf.label): $value -> $match" }
            continue
        }

        if ($WhatIf) { $result.Added += "$($lf.label): $value"; continue }
        Write-Host "Adding '$value' to list '$($list.name)' ($($lf.list_id)) for field '$($lf.label)'" -ForegroundColor Yellow
        try { $null = Set-HuduList -Id ([int]$lf.list_id) -Name $list.name -ListItems @(@{ name = $value }) } catch { }
        $after = Get-HuduListObject -ListId ([int]$lf.list_id)
        if (@($after.list_items | Where-Object { "$($_.name)".Trim() -ieq $value }).Count -gt 0) { $result.Added += "$($lf.label): $value" }
        else { $result.Failed += "$($lf.label): $value" }
    }
    return $result
}
