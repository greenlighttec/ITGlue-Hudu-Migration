# Stage: Websites. IT Glue domains -> Hudu websites, matched by URL + company.

function Invoke-StageWebsites {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $previous = Get-MigrationState -Name Websites
    $previousById = @{}; foreach ($r in $previous) { $previousById["$($r.ITGID)"] = $r }
    $items = Select-InMigrationScope -Context $Context -Items (Get-ITGItemsCached -Kind Domains)
    if ($Context.Mode -eq 'Repair') { $items = @($items | Where-Object { Test-RecordNeedsRepair $previousById["$($_.id)"] }) }
    $companies = Get-ITGCompanyLookup
    $hudu = @(Get-HuduWebsites)
    $byKey = @{}
    foreach ($w in $hudu) { $byKey[("{0}|{1}" -f "$($w.name)".TrimEnd('/').ToLowerInvariant(), $w.company_id)] = $w }
    $disable = ([bool]$Context.Settings['DisableWebsiteMonitoring']).ToString().ToLower()

    $records = [System.Collections.ArrayList]@()
    foreach ($itg in $items) {
        $name = "https://$($itg.attributes.name)"
        $companyId = Get-HuduIdFromRecord $companies["$($itg.attributes.'organization-id')"]
        $record = [pscustomobject]@{ Name = $itg.attributes.name; ITGID = $itg.id; HuduID = ''; Matched = $false; HuduObject = ''; ITGObject = $itg; Imported = '' }
        if (-not $companyId) { Add-StageCount $Result Skipped; $record.Imported = 'Skipped-No-Company'; $null = $records.Add($record); continue }

        $existing = $byKey[("{0}|{1}" -f $name.ToLowerInvariant(), $companyId)]
        if ($existing) {
            $record.HuduID = $existing.id; $record.Matched = $true; $record.HuduObject = $existing
            $prev = $previousById["$($itg.id)"]
            $record.Imported = if ($prev -and $prev.Imported -eq 'Created-By-Script') { 'Created-By-Script' } else { 'Pre-Existing' }
            Add-StageCount $Result Matched
        } elseif ($true -eq $Context.Settings['ImportDomains']) {
            $new = $null; $err = $null
            try {
                $new = New-HuduWebsite -name $name -notes $itg.attributes.notes -paused $disable -companyid $companyId -DisableDNS $disable -DisableSSL $disable -DisableWhois $disable -ErrorAction Stop
                if ($new.PSObject.Properties['website']) { $new = $new.website }
            } catch { $err = $_.Exception.Message }
            if ($new -and $new.id) {
                $record.HuduID = $new.id; $record.Matched = $true; $record.HuduObject = $new; $record.Imported = 'Created-By-Script'
                $byKey[("{0}|{1}" -f $name.ToLowerInvariant(), $companyId)] = $new
                Add-StageCount $Result Created
            } else {
                $record.Imported = 'Create-Failed'
                Add-StageCount $Result Failed
                Add-MigrationManualAction -Type 'Website - create failed' -Name $name -Company $itg.attributes.'organization-name' -Notes ($err ?? 'Hudu returned no website') -Action 'Use menu option 3 (Fix failed items)' -ITGUrl $itg.attributes.'resource-url' -Result $Result
            }
        } else { $record.Imported = 'Not-Migrated'; Add-StageCount $Result Skipped }
        $null = $records.Add($record)
    }
    Save-MigrationState -Name Websites -Value (Merge-MigrationRecords -Existing $previous -Updates $records)
}

Register-MigrationStage -Number 30 -Name Websites -Function Invoke-StageWebsites -Requires @('Companies') -Produces @('Websites') -Description 'Match / create websites from IT Glue domains'
