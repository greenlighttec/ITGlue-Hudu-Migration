# Stage: SslCertificates. IT Glue SSL certificates (export CSV) -> Hudu, for HuduCertificateBot.
# Import logic ported from John Duprey's HuduCertificateBot, Tools/Import-ITGlueSSLCertificates.ps1
# (https://github.com/JohnDuprey/HuduCertificateBot, commit b141bff). The Azure Function app is not needed:
# the import only creates assets in the bot's SSL layout with the base64 certificate; a running bot fills in the rest.
#
# Per certificate, as in the original:
#   1. A website in the same company whose name contains the certificate's name or host covers it: website checks are
#      turned on (websites this migration created only) and no asset is made.
#   2. Otherwise an asset in the SSL layout with the same name (or host) already in that company is kept as is.
#   3. Otherwise an asset is created with the certificate, notes and HTTPS check fields.
# Fixed from the original: company lookup used an undefined variable; the existing-asset check compared against the
# whole list; a 'break' after the first create skipped the rest of the company's certificates; an empty host or name
# matched every website.

function Get-SslCertificatesCsvPath {
    param([Parameter(Mandatory)]$Context)
    $exportPath = $Context.Settings['ITGLueExportPath']
    $configured = "$($Context.Settings['SslCertificatesCsv'])"
    if ($configured) {
        $p = if ([IO.Path]::IsPathRooted($configured)) { $configured } else { Join-Path $exportPath $configured }
        if (-not (Test-Path -LiteralPath $p)) { throw "SSL certificates CSV not found: $p" }
        return $p
    }
    $found = @(Get-ChildItem -LiteralPath $exportPath -File -Filter '*.csv' | Where-Object { $_.Name -match 'ssl' })
    if ($found.Count -eq 1) { return $found[0].FullName }
    if ($found.Count -gt 1) { throw "More than one SSL CSV in the export ($($found.Name -join ', ')). Set SslCertificatesCsv to the right one." }
    return $null
}

function Invoke-StageSslCertificates {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $csvPath = Get-SslCertificatesCsvPath -Context $Context
    if (-not $csvPath) { Write-Host 'No SSL certificates CSV in the export; nothing to import.' -ForegroundColor Yellow; return }
    Write-Host "SSL certificates CSV: $csvPath"
    $rows = @(Import-Csv -LiteralPath $csvPath)
    if ($rows.Count -eq 0) { Write-Host 'SSL certificates CSV is empty.'; return }
    $columns = @($rows[0].PSObject.Properties.Name)
    $missing = @('organization', 'name', 'host', 'certificate') | Where-Object { $_ -notin $columns }
    if ($missing) { throw "SSL certificates CSV is missing column(s): $($missing -join ', '). Columns: $($columns -join ', ')" }

    $layoutName = "$($Context.Settings['SslCertificatesLayoutName'])"
    if (-not $layoutName) { $layoutName = 'SSL Certificates' }
    $layout = @(Get-HuduAssetLayouts -Name $layoutName | Where-Object { $_.name -eq $layoutName }) | Select-Object -First 1
    if (-not $layout) { throw "Hudu asset layout '$layoutName' not found. It is created by HuduCertificateBot; set SslCertificatesLayoutName if it has another name." }
    $fieldKeys = Get-HuduLayoutFieldKeys -LayoutId $layout.id -Refresh
    if (-not $fieldKeys.Contains('certificate')) { throw "Layout '$layoutName' has no 'Certificate' field." }

    # IT Glue organization -> Hudu company id, from the Companies state (by IT Glue id when the CSV has one, else by IT Glue name).
    $companies = Get-MigrationState -Name Companies -Required
    $byOrgId = @{}; $byOrgName = @{}
    foreach ($c in $companies) {
        $hid = Get-HuduIdFromRecord $c
        if (-not $hid) { continue }
        $byOrgId["$($c.ITGID)"] = $hid
        $n = "$($c.ITGCompanyObject.attributes.name)"
        if (-not $n) { $n = "$($c.CompanyName)" }
        $k = $n.Trim().ToLowerInvariant()
        if (-not $byOrgName.ContainsKey($k)) { $byOrgName[$k] = [System.Collections.Generic.HashSet[int]]::new() }
        $null = $byOrgName[$k].Add($hid)
    }
    $orgIdColumn = @('organization_id', 'organization-id', 'org_id') | Where-Object { $_ -in $columns } | Select-Object -First 1

    $createdWebsiteIds = @{}
    foreach ($w in (Get-MigrationState -Name Websites)) { if ($w.Imported -eq 'Created-By-Script' -and (Get-HuduIdFromRecord $w)) { $createdWebsiteIds["$($w.HuduID)"] = $true } }
    $websitesByCompany = @{}
    foreach ($w in @(Get-HuduWebsites)) { if (-not $websitesByCompany.ContainsKey("$($w.company_id)")) { $websitesByCompany["$($w.company_id)"] = [System.Collections.ArrayList]@() }; $null = $websitesByCompany["$($w.company_id)"].Add($w) }
    $certsByCompany = @{}
    $enabledWebsites = @{}

    $previous = Get-MigrationState -Name SslCertificates
    $records = [System.Collections.ArrayList]@()
    $i = 0
    foreach ($cert in $rows) {
        $i++
        $certName = "$($cert.name)".Trim(); $certHost = "$($cert.host)".Trim()
        $label = if ($certName) { $certName } else { $certHost }
        $key = if ($cert.PSObject.Properties['id'] -and "$($cert.id)") { "$($cert.id)" } else { "$($cert.organization)|$label" }
        $record = [pscustomobject]@{ ITGID = $key; Name = $label; Host = $certHost; Organization = $cert.organization; HuduCompanyID = ''; HuduID = ''; WebsiteID = ''; Imported = '' }
        $null = $records.Add($record)
        Write-Progress -Activity 'SSL certificates' -Status $label -PercentComplete ([int](100 * $i / $rows.Count))

        if (-not $label) { $record.Imported = 'Skipped-No-Name'; Add-StageCount $Result Skipped; continue }
        $companyId = $null
        if ($orgIdColumn -and "$($cert.$orgIdColumn)") { $companyId = $byOrgId["$($cert.$orgIdColumn)"] }
        if (-not $companyId) {
            $ids = $byOrgName["$($cert.organization)".Trim().ToLowerInvariant()]
            if ($ids -and $ids.Count -eq 1) { $companyId = @($ids)[0] }
            elseif ($ids -and $ids.Count -gt 1) {
                $record.Imported = 'Skipped-Ambiguous-Company'; Add-StageCount $Result Skipped
                Add-MigrationManualAction -Type 'SSL certificate - company ambiguous' -Name $label -Company $cert.organization -Notes "IT Glue organization name matches Hudu companies $(@($ids) -join ', ')" -Action 'Create the certificate asset by hand in the right company' -Result $Result
                continue
            }
        }
        if (-not $companyId) {
            $record.Imported = 'Skipped-No-Company'; Add-StageCount $Result Skipped
            Add-MigrationManualAction -Type 'SSL certificate - no company' -Name $label -Company $cert.organization -Notes 'No migrated Hudu company for this IT Glue organization' -Action 'Create the certificate asset by hand if still needed' -Result $Result
            continue
        }
        $record.HuduCompanyID = $companyId

        # 1. A website in the company that names this certificate.
        $site = @($websitesByCompany["$companyId"]) | Where-Object { $_ -and (($certName -and "$($_.name)" -match [Regex]::Escape($certName)) -or ($certHost -and "$($_.name)" -match [Regex]::Escape($certHost))) } | Select-Object -First 1
        if ($site) {
            $record.WebsiteID = $site.id
            if ($createdWebsiteIds.ContainsKey("$($site.id)") -and -not $enabledWebsites.ContainsKey("$($site.id)") -and ($site.paused -or $site.disable_ssl -or $site.disable_whois -or $site.disable_dns)) {
                try {
                    $null = Set-HuduWebsite -Id $site.id -Name $site.name -CompanyId $site.company_id -Paused 'false' -DisableDNS 'false' -DisableSSL 'false' -DisableWhois 'false' -ErrorAction Stop
                    $enabledWebsites["$($site.id)"] = $true; Add-StageCount $Result Updated
                } catch {
                    Add-MigrationManualAction -Type 'SSL certificate - website checks not enabled' -Name $site.name -Company $cert.organization -HuduID $site.id -Notes $_.Exception.Message -Action 'Turn on SSL / DNS / Whois checks on the website' -Result $Result
                }
            }
            $record.Imported = 'Covered-By-Website'; Add-StageCount $Result Matched
            continue
        }

        # 2. An SSL asset with the same name already in the company.
        if (-not $certsByCompany.ContainsKey("$companyId")) {
            $certsByCompany["$companyId"] = [System.Collections.ArrayList]@(@(Get-HuduAssets -CompanyId $companyId -AssetLayoutId $layout.id) | Where-Object { $_ })
        }
        $existing = @($certsByCompany["$companyId"]) | Where-Object { ($certName -and $_.name -eq $certName) -or ($certHost -and $_.name -eq $certHost) } | Select-Object -First 1
        if ($existing) {
            $record.HuduID = $existing.id
            $prev = $previous | Where-Object { $_.ITGID -eq $key } | Select-Object -First 1
            $record.Imported = if ($prev -and $prev.Imported -eq 'Created-By-Script') { 'Created-By-Script' } else { 'Pre-Existing' }
            Add-StageCount $Result Matched
            continue
        }

        # 3. Create it.
        $values = [ordered]@{ certificate = "$($cert.certificate)"; notes = "$($cert.notes)" }
        if ($certHost) { $values['enable_https_check'] = $true }
        $sel = Select-FieldsPresentOnLayout -LayoutId $layout.id -Values $values
        $new = $null; $err = $null
        try {
            $new = New-HuduAsset -CompanyId $companyId -AssetLayoutId $layout.id -Name $label -Fields $sel.Fields -ErrorAction Stop
            if ($new.PSObject.Properties['asset']) { $new = $new.asset }
        } catch { $err = $_.Exception.Message }
        if ($new -and $new.id) {
            $record.HuduID = $new.id; $record.Imported = 'Created-By-Script'
            $null = $certsByCompany["$companyId"].Add($new)
            Add-StageCount $Result Created
        } else {
            $record.Imported = 'Create-Failed'; Add-StageCount $Result Failed
            Add-MigrationManualAction -Type 'SSL certificate - create failed' -Name $label -Company $cert.organization -Notes ($err ?? 'Hudu returned no asset') -Action "Re-run the SslCertificates stage, or create it by hand in '$layoutName'" -Result $Result
        }
    }
    Write-Progress -Activity 'SSL certificates' -Completed
    Save-MigrationState -Name SslCertificates -Value (Merge-MigrationRecords -Existing $previous -Updates $records)
}

Register-MigrationStage -Number 265 -Name SslCertificates -Function Invoke-StageSslCertificates -Requires @('Companies') -Produces @('SslCertificates') `
    -EnabledSetting ImportSslCertificates -ContinueOnFailure -Description 'SSL certificates from the export CSV into the HuduCertificateBot layout'
