# Stage: Assets. IT Glue flexible assets -> Hudu assets.
# Pass 1: match (previous Hudu ID -> ITGlue ID -> ITGlue URL -> single name match) or create a base asset, so every asset
#         has a Hudu ID before tags between assets are resolved.
# Pass 2: populate assets created in this run (and, in Repair mode, assets whose population failed).

function Invoke-StageAssets {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $previous = Get-MigrationState -Name Assets
    $previousById = @{}; foreach ($r in $previous) { $previousById["$($r.ITGID)"] = $r }
    $assetPasswords = Get-MigrationState -Name AssetPasswords
    $relations = Get-MigrationState -Name RelationsToCreate
    $failures = [System.Collections.ArrayList]@()
    $null = Get-MigrationState -Name LayoutFields -Required
    $layouts = @((Get-MigrationState -Name Layouts -Required) | Where-Object { (Get-HuduIdFromRecord $_) -and @($_.ITGAssets).Count -gt 0 })
    $companies = Get-ITGCompanyLookup

    if (-not $global:ITGPasswordsRaw) {
        $csv = Join-Path $Context.Settings['ITGLueExportPath'] 'passwords.csv'
        $global:ITGPasswordsRaw = if (Test-Path -LiteralPath $csv) { @(Import-Csv -LiteralPath $csv) } else { @() }
    }

    $records = [System.Collections.ArrayList]@()
    $toPopulate = [System.Collections.ArrayList]@()

    # Pass 1.
    foreach ($layout in $layouts) {
        $items = Select-MigrationItems -Context $Context -Items @($layout.ITGAssets)
        if ($Context.Mode -eq 'Repair') { $items = @($items | Where-Object { Test-RecordNeedsRepair $previousById["$($_.id)"] }) }
        if ($items.Count -eq 0) { continue }
        Write-Host "Layout '$($layout.HuduObject.name ?? $layout.Name)': $($items.Count) asset(s)" -ForegroundColor Green
        $layoutId = [int]$layout.HuduID
        $null = Sync-HuduLayoutFields -LayoutId $layoutId -DesiredFields @(Get-ITGlueMetaLayoutFields)
        $index = New-HuduAssetIndex -Assets @(Get-HuduAssets -AssetLayoutId $layoutId)
        $claimed = [System.Collections.Generic.HashSet[string]]::new()

        foreach ($itg in $items) {
            $prev = $previousById["$($itg.id)"]
            $companyId = Get-HuduIdFromRecord $companies["$($itg.attributes.'organization-id')"]
            if (-not $companyId) {
                Add-StageCount $Result Skipped
                $null = $records.Add((New-MigrationRecord -ITGObject $itg -Asset $null -Imported 'Skipped-No-Company' -MatchedBy 'None')); continue
            }
            $match = Find-HuduAssetMatch -Index $index -ITGId "$($itg.id)" -Name $itg.attributes.name -CompanyId $companyId -PreviousHuduId (Get-HuduIdFromRecord $prev) -Claimed $claimed
            if ($match.MatchedBy -eq 'Ambiguous') {
                Add-StageCount $Result Skipped
                Add-MigrationManualAction -Type 'Asset - ambiguous match' -Name $itg.attributes.name -Company $itg.attributes.'organization-name' `
                    -Notes "Hudu assets with this name: $(@($match.Candidates.id) -join ', ')" -Action 'Put the IT Glue ID into the right asset''s "ITGlue ID" field, then re-run Assets' -ITGUrl $itg.attributes.'resource-url' -Result $Result
                $null = $records.Add((New-MigrationRecord -ITGObject $itg -Asset $null -Imported 'Ambiguous' -MatchedBy 'Ambiguous')); continue
            }
            if ($match.Asset) {
                $null = $claimed.Add("$($match.Asset.id)")
                $rec = New-MigrationRecord -ITGObject $itg -Asset $match.Asset -Imported $(if ($prev -and -not (Test-RecordNeedsRepair $prev)) { $prev.Imported } else { 'Pre-Existing' }) -MatchedBy $match.MatchedBy
                if ($Context.Mode -eq 'Repair' -or ($prev -and (Test-RecordNeedsRepair $prev) -and $prev.Imported -ne 'Pre-Existing')) {
                    $null = $toPopulate.Add($rec)                      # retry population
                } elseif ($match.MatchedBy -eq 'Name') {
                    $updated = Set-HuduAssetFieldsMerged -Asset $match.Asset -Values (Get-ITGlueIdentityFieldValues -ITGObject $itg)
                    if ($updated) { $rec.HuduObject = $updated; Add-StageCount $Result Updated } else { Add-StageCount $Result Matched }
                } else { Add-StageCount $Result Matched }
                $null = $records.Add($rec); continue
            }
            if ($true -ne $Context.Settings['ImportFlexibleAssets']) {
                Add-StageCount $Result Skipped
                $null = $records.Add((New-MigrationRecord -ITGObject $itg -Asset $null -Imported 'Not-Migrated' -MatchedBy 'None')); continue
            }
            $base = Select-FieldsPresentOnLayout -LayoutId $layoutId -Values (Get-ITGlueIdentityFieldValues -ITGObject $itg)
            $new = $null; $err = $null
            try { $new = (New-HuduAsset -name $itg.attributes.name -company_id $companyId -asset_layout_id $layoutId -fields $base.Fields -ErrorAction Stop).asset } catch { $err = $_.Exception.Message }
            if (-not $new -or -not $new.id) {
                Add-StageCount $Result Failed
                $null = $failures.Add([pscustomobject]@{ Stage = 'Create'; Name = $itg.attributes.name; ITGID = $itg.id; HuduID = $null; HuduLayoutID = $layoutId; CompanyID = $companyId; Error = ($err ?? 'Hudu returned no asset'); ITG_URL = $itg.attributes.'resource-url' })
                Add-MigrationManualAction -Type 'Asset - create failed' -Name $itg.attributes.name -Company $itg.attributes.'organization-name' -Notes ($err ?? 'Hudu returned no asset') -Action 'Use menu option 3 (Fix failed items)' -ITGUrl $itg.attributes.'resource-url' -Result $Result
                $null = $records.Add((New-MigrationRecord -ITGObject $itg -Asset $null -Imported 'Create-Failed' -MatchedBy 'None')); continue
            }
            Add-HuduAssetToIndex -Index $index -Asset $new -ITGId "$($itg.id)"
            $null = $claimed.Add("$($new.id)")
            $rec = New-MigrationRecord -ITGObject $itg -Asset $new -Imported 'First Pass' -MatchedBy 'Created'
            $null = $records.Add($rec); $null = $toPopulate.Add($rec)
        }
    }

    # Make every asset (new and old) visible to tag resolution in pass 2.
    $merged = Merge-MigrationRecords -Existing $previous -Updates $records
    Set-Variable -Name MatchedAssets -Scope Global -Value $merged

    # Pass 2.
    $n = 0
    foreach ($rec in $toPopulate) {
        $n++
        $itg = $rec.ITGObject
        $asset = $rec.HuduObject
        $layoutId = [int]$asset.asset_layout_id; $companyId = [int]$asset.company_id
        $payload = Get-RepairAssetPayload -UpdateAsset $rec -HuduAssetId ([int]$asset.id)
        $specs = Get-AssetFieldSpecsToCreate -LayoutId $layoutId -Payload $payload -ITGTypeId "$($itg.attributes.'flexible-asset-type-id')"
        $write = Invoke-HuduAssetWrite -Name $itg.attributes.name -LayoutId $layoutId -CompanyId $companyId -HuduAsset $asset -Payload $payload -FieldSpecs $specs
        if ($write.Asset) {
            $rec.HuduObject = $write.Asset; $rec.HuduID = $write.Asset.id; $rec.Imported = 'Created-By-Script'
            if ($rec.MatchedBy -eq 'Created') { Add-StageCount $Result Created } else { Add-StageCount $Result Updated }
            foreach ($wid in $payload.WebsiteIds) { try { $null = New-HuduRelation -FromableType 'Asset' -ToableType 'Website' -FromableID $write.Asset.id -ToableID $wid } catch { } }
            foreach ($r in $payload.Relations) { $r.hudu_from_id = $write.Asset.id; $null = $relations.Add($r) }
            foreach ($p in $payload.AssetPasswords) { $null = $assetPasswords.Add($p) }
            if ($write.Dropped.Count -gt 0) {
                $null = $failures.Add([pscustomobject]@{ Stage = 'Update-PartialFields'; Name = $rec.Name; ITGID = $rec.ITGID; HuduID = $rec.HuduID; HuduLayoutID = $layoutId; CompanyID = $companyId; Error = $null; DroppedFields = $write.Dropped; ITG_URL = $itg.attributes.'resource-url' })
                Add-MigrationManualAction -Type 'Asset - fields not saved' -Name $rec.Name -Company $itg.attributes.'organization-name' -HuduID $rec.HuduID -Field ($write.Dropped -join ', ') -Notes 'These fields could not be added to the layout' -Action 'Add the fields and re-enter the values' -HuduUrl $write.Asset.url -ITGUrl $itg.attributes.'resource-url' -Result $Result
            }
        } else {
            $rec.Imported = 'Update-Failed'
            Add-StageCount $Result Failed
            $null = $failures.Add([pscustomobject]@{ Stage = 'Update'; Name = $rec.Name; ITGID = $rec.ITGID; HuduID = $rec.HuduID; HuduLayoutID = $layoutId; CompanyID = $companyId; Error = $write.Error; ITG_URL = $itg.attributes.'resource-url' })
            Add-MigrationManualAction -Type 'Asset - population failed' -Name $rec.Name -Company $itg.attributes.'organization-name' -HuduID $rec.HuduID -Notes $write.Error -Action 'Fix the cause and use menu option 3 (Fix failed items)' -HuduUrl $asset.url -ITGUrl $itg.attributes.'resource-url' -Result $Result
        }
        if ($n % 25 -eq 0) { Write-Host "  populated $n / $($toPopulate.Count)" -ForegroundColor DarkGray }
    }

    # Deduplicate queued relations (re-runs) and save.
    $seen = [System.Collections.Generic.HashSet[string]]::new()
    $relations = @($relations | Where-Object { $_ -and -not [string]::IsNullOrWhiteSpace("$($_.hudu_from_id)") -and $seen.Add("$($_.hudu_from_id)|$($_.relation_type)|$($_.itg_to_id)") })
    Save-MigrationState -Name Assets -Value $merged
    Save-MigrationState -Name AssetPasswords -Value $assetPasswords
    Save-MigrationState -Name RelationsToCreate -Value $relations -Depth 20
    Save-MigrationState -Name FailedAssetWrites -Value $failures -Depth 20
}

Register-MigrationStage -Number 70 -Name Assets -Function Invoke-StageAssets -Requires @('Companies', 'Layouts', 'LayoutFields') -Produces @('Assets', 'AssetPasswords', 'RelationsToCreate') `
    -EnabledWhen { $true -eq $args[0].Settings['ImportFlexibleAssets'] -or $true -eq $args[0].Settings['ImportFlexibleAssetLayouts'] } -Description 'Match / create / populate flexible assets'
