# Stage: Companies. Matches IT Glue organizations to Hudu companies by name and creates the rest.

function Resolve-CompanyScope {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)][array]$AllCompanies)
    if ($true -ne $Context.Settings['ScopedMigration']) { return ,$AllCompanies }
    $ids = @($Context.Settings['ScopedCompanyITGIds'] | Where-Object { $_ } | ForEach-Object { "$_" })
    if ($ids.Count -eq 0) {
        if (-not (Test-MigrationCanPrompt)) { throw "Scoped migration is on but no companies are selected. Set them in the menu: Change settings > Scope." }
        $chosen = Set-MigrationScope -AllITGCompanies $AllCompanies -InternalCompany $Context.Settings['InternalCompany']
        $ids = @($chosen | ForEach-Object { "$($_.id)" })
        Save-MigrationSetting -Context $Context -Name 'ScopedCompanyITGIds' -Value $ids
        Write-Host "Saved the selected scope ($($ids.Count) companies) to the settings file." -ForegroundColor Green
    }
    $internal = "$($Context.Settings['InternalCompany'])"
    $scoped = @($AllCompanies | Where-Object { "$($_.id)" -in $ids -or $_.attributes.name -eq $internal })
    $global:ScopedCompanyIds = @($scoped | ForEach-Object { "$($_.id)" })
    Write-Host "Companies in scope: $($scoped.Count) of $($AllCompanies.Count)" -ForegroundColor Yellow
    return ,$scoped
}

function Resolve-MergedOrganizationTypes {
    # Optional: IT Glue organization types whose companies all go into one existing Hudu company. Chosen once, saved.
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)][array]$Companies)
    if ($true -ne $Context.Settings['MergedOrganizationTypes']) { return $null }
    $types = @($Context.Settings['MergedOrganizationTypeNames'] | Where-Object { $_ })
    $targetId = $Context.Settings['MergedOrganizationTargetCompanyId']
    if ($types.Count -eq 0 -or -not $targetId) {
        if (-not (Test-MigrationCanPrompt)) { throw "Merging organization types is on but the types / target company are not set. Set them in the menu: Change settings > Scope." }
        $unique = @($Companies.attributes.'organization-type-name' | Where-Object { $_ } | Sort-Object -Unique)
        $types = @(Select-ObjectFromList -objects $unique -message "Select an IT Glue organization type to merge into a single Hudu company")
        $targetId = Read-Host "Hudu company ID to merge $($types -join ', ') into"
        Save-MigrationSetting -Context $Context -Name 'MergedOrganizationTypeNames' -Value $types
        Save-MigrationSetting -Context $Context -Name 'MergedOrganizationTargetCompanyId' -Value $targetId
    }
    $target = Get-HuduCompanies -id $targetId
    if (-not $target) { throw "Hudu company $targetId (merge target for organization types $($types -join ', ')) was not found." }
    return [pscustomobject]@{ Types = $types; TargetCompany = $target }
}

function Invoke-StageCompanies {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $previous = Get-MigrationState -Name Companies
    $previousById = @{}; foreach ($r in $previous) { $previousById["$($r.ITGID)"] = $r }

    $all = Get-ITGItemsCached -Kind Organizations
    $scoped = Resolve-CompanyScope -Context $Context -AllCompanies $all
    $merge = Resolve-MergedOrganizationTypes -Context $Context -Companies $scoped
    $csvPath = Join-Path $Context.Settings['ITGLueExportPath'] 'organizations.csv'
    $csvById = @{}; foreach ($row in @(Import-Csv -LiteralPath $csvPath)) { $csvById["$($row.id)"] = $row }
    $huduCompanies = @(Get-HuduCompanies)
    $internalName = "$($Context.Settings['InternalCompany'])"

    # Unique names over the whole scope (stable across filtered runs): the 2nd "Acme" becomes "Acme-1", etc.
    # Names are compared after normalizing (HTML entities, non-breaking/repeated spaces, trim, case), because Hudu
    # treats "KCBS TV" and "KCBS TV " as the same name; comparing raw strings let those through to a create that fails.
    # A generated "-N" name must also not equal a real IT Glue name (e.g. an org already called "POS Credit Corporation-2").
    $normName = { param($s) ([System.Net.WebUtility]::HtmlDecode("$s") -replace '[\s\u00A0]+', ' ').Trim() }
    $taken = @{}; foreach ($c in $all) { $taken[(& $normName $c.attributes.name).ToLowerInvariant()] = $true }
    $nameSeen = @{}; $uniqueName = @{}
    foreach ($c in ($scoped | Sort-Object { [int64]"$($_.id)" })) {
        $n = & $normName $c.attributes.name
        $key = $n.ToLowerInvariant()
        if (-not $nameSeen.ContainsKey($key)) { $nameSeen[$key] = 0; $uniqueName["$($c.id)"] = $n; continue }
        do { $nameSeen[$key]++; $candidate = "$n-$($nameSeen[$key])" } while ($taken.ContainsKey($candidate.ToLowerInvariant()))
        $taken[$candidate.ToLowerInvariant()] = $true
        $uniqueName["$($c.id)"] = $candidate
    }

    $toProcess = Select-MigrationItems -Context $Context -Items $scoped -IsCompany
    if ($Context.Mode -eq 'Repair') { $toProcess = @($toProcess | Where-Object { -not (Get-HuduIdFromRecord $previousById["$($_.id)"]) }) }

    $records = [System.Collections.ArrayList]@()
    foreach ($itg in $toProcess) {
        $name = $uniqueName["$($itg.id)"]
        $prev = $previousById["$($itg.id)"]
        $hudu = $null; $err = $null
        if ($merge -and "$($itg.attributes.'organization-type-name')" -in $merge.Types) { $hudu = $merge.TargetCompany }
        if (-not $hudu -and (Get-HuduIdFromRecord $prev)) { $hudu = $huduCompanies | Where-Object { "$($_.id)" -eq "$(Get-HuduIdFromRecord $prev)" } | Select-Object -First 1 }
        if (-not $hudu) { $hudu = $huduCompanies | Where-Object { $_.name -eq $name } | Select-Object -First 1 }
        $imported = if ($hudu) { if ($prev -and $prev.Imported -eq 'Created-By-Script') { 'Created-By-Script' } else { 'Pre-Existing' } } else { '' }

        if (-not $hudu -and $true -eq $Context.Settings['ImportCompanies']) {
            $csv = $csvById["$($itg.id)"]
            $notes = "$($csv.quick_notes)"
            if ($csv.alert) { $notes = "<div class='callout callout-warning'>$($csv.alert)</div>" + $notes }
            $primary = @((Get-ITGItemsCached -Kind Locations) | Where-Object { "$($_.attributes.'organization-id')" -eq "$($itg.id)" -and $_.attributes.primary -eq $true })
            $splat = @{
                name        = $name
                nickname    = $itg.attributes.'short-name'
                notes       = $notes
                CompanyType = $itg.attributes.'organization-type-name'
            }
            if ($primary.Count -eq 1) {
                $p = $primary[0].attributes
                $splat += @{ address_line_1 = $p.'address-1'; address_line_2 = $p.'address-2'; city = $p.city; state = $p.'region-name'; zip = $p.'postal-code'; country_name = $p.'country-name'; phone_number = $p.phone; fax_number = $p.fax }
            }
            try { $hudu = (New-HuduCompany @splat -ErrorAction Stop).company } catch { $hudu = $null; $err = $_.Exception.Message }
            if ($hudu -and $hudu.id) {
                Write-Host "Created company: $name (id $($hudu.id))"
                $imported = 'Created-By-Script'; Add-StageCount $Result Created
                $huduCompanies += $hudu
            } else {
                Write-Host "FAILED to create company: [$name] (IT Glue id $($itg.id))" -ForegroundColor Red
                Add-StageCount $Result Failed
                Add-MigrationManualAction -Type 'Company - create failed' -Name $name -Notes ($err ?? 'Hudu returned no company') -Action 'Fix the cause and use menu option 3 (Fix failed items)' -ITGUrl $itg.attributes.'resource-url' -Result $Result
                $imported = 'Create-Failed'; $hudu = $null
            }
        } elseif ($hudu) { Add-StageCount $Result Matched }
        else { Add-StageCount $Result Skipped; $imported = 'Not-Migrated' }

        $null = $records.Add([pscustomobject]@{
            CompanyName       = $name
            ITGID             = $itg.id
            HuduID            = if ($hudu) { $hudu.id } else { '' }
            Matched           = [bool]$hudu
            InternalCompany   = ($itg.attributes.name -eq $internalName)
            HuduCompanyObject = if ($hudu) { $hudu } else { '' }
            ITGCompanyObject  = $itg
            Imported          = $imported
        })
    }

    $all = Merge-MigrationRecords -Existing $previous -Updates $records
    $internalCount = @($all | Where-Object { $_.InternalCompany -eq $true }).Count
    if ($internalCount -ne 1 -and $true -ne $Context.Settings['PlaceInternalDocsInInternalCompany']) {
        throw "Expected exactly one IT Glue organization named '$internalName' (your internal company); found $internalCount. Fix it in the menu: Change settings > Knowledge base."
    }
    Save-MigrationState -Name Companies -Value $all
    $null = Get-ITGCompanyLookup   # warms lookups used by later stages
}

Register-MigrationStage -Number 10 -Name Companies -Function Invoke-StageCompanies -Produces @('Companies') -Description 'Match / create companies'
