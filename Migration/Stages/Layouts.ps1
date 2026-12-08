# Stage: Layouts. IT Glue flexible asset types -> Hudu asset layouts. Existing layouts only ever get fields appended.

function Get-HuduIconFromITG {
    param([AllowNull()][string]$Icon)
    if ([string]::IsNullOrWhiteSpace($Icon)) { return 'circle' }
    $map = $global:FontAwesomeUpgrade ?? (Get-FontAwesomeMap)
    if ($map."$Icon") { return $map."$Icon" }
    $i = $Icon -replace '-o-', '-'
    if ($i.Length -gt 2 -and $i.EndsWith('-o')) { $i = $i.Substring(0, $i.Length - 2) }
    return $i
}

function ConvertTo-HuduLayoutFieldSpec {
    <#
    One IT Glue flexible asset field -> @{ Spec = Hudu layout field hashtable or $null; Supported; SubKind }.
    Tag fields that link to other Hudu layouts become AssetTag fields when that layout exists.
    #>
    param(
        [Parameter(Mandatory)]$ITGField,
        [Parameter(Mandatory)][string]$HuduLayoutName,
        [AllowNull()][array]$FlexAssets,
        [hashtable]$FullyPopulated = @{},
        [AllowNull()][array]$Layouts
    )
    $a = $ITGField.attributes
    $required = $false
    if ($a.kind -ne 'Tag') { $required = ([bool]$a.required) -and ($true -eq $FullyPopulated["$($a.'name-key')"]) }
    $spec = @{ label = $a.name; show_in_list = $a.'show-in-list'; position = $a.order; required = $required; hint = $a.hint }
    $supported = $true; $subKind = ''
    switch ($a.kind) {
        'Checkbox' { $spec.field_type = 'CheckBox' }
        'Date'     { $spec.field_type = 'Date'; $spec.expiration = $a.expiration }
        'Header'   { $spec.field_type = 'Heading' }
        'Number'   { $spec.field_type = 'Number' }
        'Percent'  { $spec.field_type = 'Number' }
        'Text'     { $spec.field_type = 'Text' }
        'Textbox'  { $spec.field_type = 'RichText' }
        'Password' { $spec.field_type = 'Password' }
        'Upload'   { $supported = $false }   # handled by Add-HuduAttachmentsViaAPI.ps1 during wrap-up
        'Select' {
            $listName = "$HuduLayoutName-$($a.name)"
            $items = @(Get-NormalizedDropdownOptions -OptionsRaw "$($a.'default-value')")
            if (@($FlexAssets).Count -gt 0) { $items = @($items; Get-ITGFieldUniqueValues -FlexAssets $FlexAssets -FieldKey $a.'name-key') }
            $items = @($items | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Sort-Object { $_.ToLowerInvariant().Trim() } -Unique)
            $list = Get-HuduLists -name $listName | Select-Object -First 1
            if (-not $list) { $list = New-HuduList -Items $items -Name (Get-UniqueListName -BaseName $listName -allowReuse $false) }
            if ($list.PSObject.Properties['list']) { $list = $list.list }
            $spec.list_id = $list.id
            $spec.field_type = 'ListSelect'
        }
        'Tag' {
            $subKind = ("$($a.'tag-type')" -split ':')[0]
            $linkLayout = switch ($subKind) {
                'Contacts'          { Get-HuduAssetLayouts -name $ConImportAssetLayoutName | Select-Object -First 1 }
                'Configurations'    { Get-HuduAssetLayouts -name $global:ConfigImportAssetLayoutName | Select-Object -First 1 }
                'Locations'         { Get-HuduAssetLayouts -name $LocImportAssetLayoutName | Select-Object -First 1 }
                'FlexibleAssetType' {
                    $targetType = ("$($a.'tag-type')" -split ' ')[1]
                    $target = @($Layouts | Where-Object { "$($_.ITGID)" -eq "$targetType" }) | Select-Object -First 1
                    if (Get-HuduIdFromRecord $target) { [pscustomobject]@{ id = $target.HuduID } }
                }
                default { $null }   # Documents, Passwords, Organizations, Checklists, Domains: relations later; others unsupported
            }
            if ($linkLayout -and $linkLayout.id) { $spec.field_type = 'AssetTag'; $spec.linkable_id = $linkLayout.id }
            else { $supported = $false }
        }
        default { $supported = $false }
    }
    return [pscustomobject]@{ Spec = $(if ($supported) { $spec } else { $null }); Supported = $supported; SubKind = $subKind; Field = $spec }
}

function Invoke-StageLayouts {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $previous = Get-MigrationState -Name Layouts
    $previousById = @{}; foreach ($r in $previous) { $previousById["$($r.ITGID)"] = $r }
    $previousFields = Get-MigrationState -Name LayoutFields
    $prefix = "$($Context.Settings['FAPromptPrefix'])"

    # Layout that configuration tags link to: the one most configurations landed in.
    $global:ConfigImportAssetLayoutName = ((Get-MigrationState -Name Configurations).HuduObject | Where-Object { $_ } | Group-Object asset_type | Sort-Object Count -Descending | Select-Object -First 1).Name
    if (-not $global:ConfigImportAssetLayoutName) { $global:ConfigImportAssetLayoutName = "$($Context.Settings['ConPromptPrefix'])$ConfigMigrationName" }

    $types = @((Get-ITGItemsCached -Kind FlexibleAssetTypes) | Where-Object { $_ })
    if ($true -eq $Context.Settings['skipIntegratorLayouts']) { $types = @($types | Where-Object { -not (Test-ITGlueIntegratorLayoutName "$($_.attributes.name)") }) }
    if ($Context.Filter.ITGIds.Count -gt 0) { $types = @($types | Where-Object { "$($_.id)" -in $Context.Filter.ITGIds }) }
    $huduLayouts = @(Get-HuduAssetLayouts)

    # Gather assets per type first so layouts without assets in scope are skipped and collisions are only checked for real work.
    $work = foreach ($t in $types) {
        $assets = Select-InMigrationScope -Context ([pscustomobject]@{ Settings = $Context.Settings; Filter = [pscustomobject]@{ ITGIds = @(); CompanyITGIds = $Context.Filter.CompanyITGIds } }) -Items (Get-ITGFlexibleAssetsCached -TypeId "$($t.id)")
        [pscustomobject]@{ Type = $t; Assets = $assets; Target = "$prefix$($t.attributes.name)"; Existing = ($huduLayouts | Where-Object { $_.name -ieq "$prefix$($t.attributes.name)" } | Select-Object -First 1) }
    }
    $collisions = @($work | Where-Object { $_.Existing -and $_.Assets.Count -gt 0 -and "$($previousById["$($_.Type.id)"].Imported)" -ne 'Created-By-Script' -and -not (Get-HuduIdFromRecord $previousById["$($_.Type.id)"]) })
    if ($collisions.Count -gt 0 -and "$($Context.Settings['LayoutCollisionPolicy'])" -ne 'Merge') {
        $list = ($collisions | ForEach-Object { "'$($_.Target)' (Hudu layout $($_.Existing.id))" }) -join ', '
        throw "These target layouts already exist in Hudu: $list. Rename them, change the layout prefix, or choose Merge (adds missing fields, never removes) in the menu: Change settings > Naming."
    }

    $records = [System.Collections.ArrayList]@()
    $fieldsOut = [System.Collections.ArrayList]@()
    foreach ($w in $work) {
        $t = $w.Type
        $prev = $previousById["$($t.id)"]
        $record = [pscustomobject]@{ Name = $t.attributes.name; ITGID = $t.id; HuduID = ''; Matched = $false; HuduObject = ''; ITGObject = $t; ITGAssets = @($w.Assets); Imported = '' }
        if ($w.Assets.Count -eq 0) {
            Write-Host "Layout '$($t.attributes.name)': no assets in scope, skipped." -ForegroundColor DarkGray
            $record.Imported = 'Skipped-No-Assets'; Add-StageCount $Result Skipped; $null = $records.Add($record); continue
        }
        $layout = $w.Existing
        if ($layout) {
            $record.Imported = if ($prev -and $prev.Imported -eq 'Created-By-Script') { 'Created-By-Script' } else { 'Pre-Existing' }
            Add-StageCount $Result Matched
        } elseif ($true -eq $Context.Settings['ImportFlexibleAssetLayouts']) {
            $meta = @(Get-ITGlueMetaLayoutFields | ForEach-Object { $_.Clone() })
            $created = New-HuduAssetLayout -name $w.Target -icon "fas fa-$(Get-HuduIconFromITG $t.attributes.icon)" -color "$LayoutIconBackGroundColor" -icon_color "$LayoutIconForegroundColor" -include_passwords $true -include_photos $true -include_comments $true -include_files $true -fields $meta
            $newId = $created.asset_layout.id
            if (-not $newId) {
                $record.Imported = 'Create-Failed'; Add-StageCount $Result Failed
                Add-MigrationManualAction -Type 'Layout - create failed' -Name $w.Target -Notes 'Hudu returned no layout' -Action 'Run Layouts again (menu option 2)' -Result $Result
                $null = $records.Add($record); continue
            }
            $layout = Get-HuduAssetLayouts -layoutid $newId
            $record.Imported = 'Created-By-Script'; Add-StageCount $Result Created
        } else {
            $record.Imported = 'Not-Migrated'; Add-StageCount $Result Skipped; $null = $records.Add($record); continue
        }
        $record.HuduID = $layout.id; $record.HuduObject = $layout; $record.Matched = $true
        $null = $records.Add($record)
    }

    # Fields: after all layouts exist so flexible-asset tag fields can link to each other.
    $allRecords = Merge-MigrationRecords -Existing $previous -Updates $records
    foreach ($record in $records | Where-Object { Get-HuduIdFromRecord $_ }) {
        $t = $record.ITGObject
        Write-Host "Fields for layout '$($record.HuduObject.name)'" -ForegroundColor Green
        $MigrationName = 'flexible asset fields'
        $itgFields = @(Import-ITGlueItems -ItemSelect { (Get-ITGlueFlexibleAssetFields -page_size 1000 -page_number $i -flexible_asset_type_id $t.id).data } | Where-Object { $_ })
        $populated = if ($itgFields.Count -gt 0 -and @($record.ITGAssets).Count -gt 0) { Get-ITGFieldPopulated -FlexLayoutFields $itgFields -FlexAssets @($record.ITGAssets) } else { @{} }
        $specs = [System.Collections.ArrayList]@()
        foreach ($f in $itgFields) {
            $conv = ConvertTo-HuduLayoutFieldSpec -ITGField $f -HuduLayoutName $record.HuduObject.name -FlexAssets @($record.ITGAssets) -FullyPopulated $populated -Layouts $allRecords
            if ($conv.Spec) { $null = $specs.Add($conv.Spec) }
            $null = $fieldsOut.Add([pscustomobject]@{
                LayoutName = $record.Name; FieldName = $f.attributes.name; FieldType = $f.attributes.kind; FieldSubType = $conv.SubKind
                HuduLayoutID = $record.HuduID; IGLayoutID = $record.ITGID; ITGParsedName = $f.attributes.'name-key'
                HuduParsedName = ("$($f.attributes.name)" -replace ' ', '_').ToLower(); Supported = $conv.Supported; HuduLayoutField = $conv.Field
            })
        }
        $desired = @(Get-ITGlueMetaLayoutFields) + @($specs)
        $createdNow = ($record.Imported -eq 'Created-By-Script' -and -not (Get-HuduIdFromRecord $previousById["$($record.ITGID)"]))
        $sync = Sync-HuduLayoutFields -LayoutId ([int]$record.HuduID) -DesiredFields $desired -KeepRequired:$createdNow
        foreach ($fail in $sync.Failed) { Add-MigrationManualAction -Type 'Layout field' -Name $record.HuduObject.name -Field $fail -Notes "Field could not be added: $($sync.Error)" -Action 'Add the field manually' -Result $Result }
        foreach ($mm in $sync.TypeMismatches) { Add-MigrationManualAction -Type 'Layout field type differs' -Name $record.HuduObject.name -Field $mm.Label -Notes "Existing $($mm.ExistingType), IT Glue $($mm.IncomingType); existing kept" -Action 'Check values in this field after migration' -Result $Result }
        if (-not (Get-HuduAssetLayouts -layoutid $record.HuduID).active) { $null = Set-HuduAssetLayout -id $record.HuduID -Active $true }
        $record.HuduObject = Get-HuduAssetLayouts -layoutid $record.HuduID
    }

    # LayoutFields: replace entries of the layouts processed now, keep the others.
    $processed = @($records | ForEach-Object { "$($_.ITGID)" })
    $keptFields = @($previousFields | Where-Object { "$($_.IGLayoutID)" -notin $processed })
    Save-MigrationState -Name LayoutFields -Value (@($keptFields) + @($fieldsOut))
    Save-MigrationState -Name Layouts -Value (Merge-MigrationRecords -Existing $previous -Updates $records)
}

function Test-ITGlueIntegratorLayoutName {
    param([string]$Name)
    return ($Name -ilike '*(auto)*' -or $Name -ilike '*(liongard)*')
}

Register-MigrationStage -Number 60 -Name Layouts -Function Invoke-StageLayouts -Requires @('Companies', 'Configurations', 'Contacts', 'Locations') -Produces @('Layouts', 'LayoutFields') `
    -EnabledWhen { $true -eq $args[0].Settings['ImportFlexibleAssetLayouts'] -or $true -eq $args[0].Settings['ImportFlexibleAssets'] } -Description 'Match / create flexible asset layouts and their fields'
