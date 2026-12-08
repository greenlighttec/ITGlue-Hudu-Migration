# Stage: Passwords. IT Glue passwords -> Hudu passwords.
# Matching (so re-runs don't duplicate): previous record's Hudu ID, else name + username in the same company.
# Passwords that live in flexible asset fields were written into the asset by the Assets stage and are not created again.

function Get-ValidatedOtpSecret {
    param($Secret, [string]$PasswordName)
    $otp = "$Secret".Trim().ToUpper()
    if (-not $otp) { return $null }
    if ($otp -match '^[A-Z2-7]+$' -and $otp.Length -ge 16 -and $otp.Length -le 80) { return $otp }
    Write-Warning "Invalid OTP secret for $PasswordName (value not shown); not migrated."
    return $null
}

function Invoke-StagePasswords {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $previous = Get-MigrationState -Name Passwords
    $previousById = @{}; foreach ($r in $previous) { $previousById["$($r.ITGID)"] = $r }
    $companies = Get-ITGCompanyLookup
    $websites = Get-MigrationState -Name Websites
    $assetPasswords = Get-MigrationState -Name AssetPasswords
    $assetPasswordIds = @{}; foreach ($p in $assetPasswords) { if ($p.Imported -eq 'Into Asset') { $assetPasswordIds["$($p.ITGID)"] = $p } }

    $items = Select-InMigrationScope -Context $Context -Items (Get-ITGItemsCached -Kind Passwords)
    if ($Context.Mode -eq 'Repair') { $items = @($items | Where-Object { Test-RecordNeedsRepair $previousById["$($_.id)"] }) }

    # Password values and OTP secrets come from the export CSV; items not in it are fetched one by one.
    $csv = Join-Path $Context.Settings['ITGLueExportPath'] 'passwords.csv'
    $raw = @{}
    if (Test-Path -LiteralPath $csv) { foreach ($row in Import-Csv -LiteralPath $csv) { $raw["$($row.id)"] = $row } }

    $huduByCompany = @{}
    $records = [System.Collections.ArrayList]@()
    foreach ($itg in $items) {
        $a = $itg.attributes
        $record = [pscustomobject]@{ Name = $a.name; ITGID = $itg.id; HuduID = ''; Matched = $false; HuduObject = ''; ITGObject = $itg; Imported = '' }
        $companyId = Get-HuduIdFromRecord $companies["$($a.'organization-id')"]
        if (-not $companyId) { $record.Imported = 'Skipped-No-Company'; Add-StageCount $Result Skipped; $null = $records.Add($record); continue }

        if ($a.'resource-type' -eq 'flexible-asset-traits') {
            if ($assetPasswordIds.ContainsKey("$($itg.id)")) { $record.Imported = 'Into Asset'; $record.HuduID = $assetPasswordIds["$($itg.id)"].HuduID; Add-StageCount $Result Matched }
            else {
                $record.Imported = 'Asset-Field-Not-Migrated'; Add-StageCount $Result Skipped
                Add-MigrationManualAction -Type 'Asset password field' -Name $a.name -Company $a.'organization-name' -Notes 'Password from a flexible asset field was not written into its asset' -Action 'Add the password to the asset manually' -ITGUrl $a.'parent-url' -Result $Result
            }
            $null = $records.Add($record); continue
        }

        # Existing Hudu password: previous record, else name + username in the company.
        if (-not $huduByCompany.ContainsKey("$companyId")) { $huduByCompany["$companyId"] = @(Get-HuduPasswords -CompanyId $companyId) }
        $existing = $null
        $prevId = Get-HuduIdFromRecord $previousById["$($itg.id)"]
        if ($prevId) { $existing = $huduByCompany["$companyId"] | Where-Object { "$($_.id)" -eq "$prevId" } | Select-Object -First 1 }
        if (-not $existing) {
            $same = @($huduByCompany["$companyId"] | Where-Object { "$($_.name)" -eq "$($a.name)" -and "$($_.username)" -eq "$($a.username)" })
            if ($same.Count -eq 1) { $existing = $same[0] }
        }
        if ($existing) {
            $record.HuduID = $existing.id; $record.Matched = $true; $record.HuduObject = $existing
            $record.Imported = if ($previousById["$($itg.id)"].Imported -eq 'Created-By-Script') { 'Created-By-Script' } else { 'Pre-Existing' }
            Add-StageCount $Result Matched; $null = $records.Add($record); continue
        }
        if ($true -ne $Context.Settings['ImportPasswords']) { $record.Imported = 'Not-Migrated'; Add-StageCount $Result Skipped; $null = $records.Add($record); continue }

        $row = $raw["$($itg.id)"]
        $value = $row.password; $otpRaw = $row.otp_secret
        if (-not $row) {
            $full = (Get-ITGluePasswords -id $itg.id -include related_items).data
            if ($full) { $itg = $full; $a = $full.attributes; $record.ITGObject = $full; $value = $a.password }
        }

        $parentType = $null; $parentId = $null; $websiteId = $null
        if ($a.'resource-id') {
            if ($a.'resource-type' -eq 'domains') {
                $websiteId = ($websites | Where-Object { "$($_.ITGID)" -eq "$($a.'resource-id')" } | Select-Object -First 1).HuduID
            } else {
                $parent = Find-MigratedItem -ITGID $a.'resource-id'
                if (Get-HuduIdFromRecord $parent) { $parentType = 'Asset'; $parentId = [int]$parent.HuduID }
            }
        }

        $splat = @{
            name        = "$($a.name)"
            company_id  = $companyId
            description = $a.notes
            in_portal   = $false
            password    = $value
            url         = $(if ($a.url) { $a.url } else { $null })
            username    = $a.username
            otpsecret   = (Get-ValidatedOtpSecret -Secret $otpRaw -PasswordName $a.name)
        }
        if ($parentType -and $parentId) { $splat.passwordable_type = $parentType; $splat.passwordable_id = $parentId }
        if ([string]::IsNullOrWhiteSpace($value)) {
            if ($true -eq $Context.Settings['AllowEmptyPasswords']) { $splat.password = 'A256GCM.WAS-BLANK-REPLACE-WITH-REAL-PASSWORD' }
            else {
                $record.Imported = 'Skipped-Empty'; Add-StageCount $Result Skipped
                Add-MigrationManualAction -Type 'Password - empty' -Name $a.name -Company $a.'organization-name' -Notes 'Password value is empty (vaulted?)' -Action 'Create the password manually' -ITGUrl $a.'resource-url' -Result $Result
                $null = $records.Add($record); continue
            }
        }
        $new = $null; $err = $null
        try { $new = (New-HuduPassword @splat -ErrorAction Stop).asset_password } catch { $err = $_.Exception.Message }
        if (-not $new -or -not $new.id) {
            $record.Imported = 'Create-Failed'; Add-StageCount $Result Failed
            Add-MigrationManualAction -Type 'Password - create failed' -Name $a.name -Company $a.'organization-name' -Notes ($err ?? 'Hudu returned no password') -Action 'Use menu option 3 (Fix failed items)' -ITGUrl $a.'resource-url' -Result $Result
            $null = $records.Add($record); continue
        }
        if ($websiteId) {
            $rel = $null; try { $rel = New-HuduRelation -FromableType 'Website' -FromableID $websiteId -ToableType 'AssetPassword' -ToableID $new.id -Description 'Imported IT Glue domain password' } catch { }
            if (-not $rel) { Add-MigrationManualAction -Type 'Domain password relation' -Name $a.name -Company $a.'organization-name' -HuduID $new.id -Notes "Could not relate to website $websiteId" -Action 'Relate the password to its website manually' -HuduUrl $new.url -Result $Result }
        }
        $record.HuduID = $new.id; $record.Matched = $true; $record.HuduObject = $new; $record.Imported = 'Created-By-Script'
        $huduByCompany["$companyId"] += $new
        Add-StageCount $Result Created
        $null = $records.Add($record)
    }
    Save-MigrationState -Name Passwords -Value (Merge-MigrationRecords -Existing $previous -Updates $records)
}

Register-MigrationStage -Number 100 -Name Passwords -Function Invoke-StagePasswords -Requires @('Companies', 'Websites') -Produces @('Passwords') -Description 'Match / create passwords'
