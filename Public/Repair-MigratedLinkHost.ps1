# Fixes content the migration already wrote to Hudu while Hudu was configured with the wrong domain.
#
# Use from the session the migration ran in, after the migration logs' HuduObject urls are corrected (needs
# $MatchedCompanies, $MatchedArticles, $MatchedPasswords, $MatchedAssetPasswords, $MatchedAssets in scope):
#
#   . .\Public\Repair-MigratedLinkHost.ps1
#   $r = Repair-MigratedLinkHost -WrongHost 'cnsit.com' -CorrectBaseUrl 'https://dev.docs.cnsit.com' -DryRun
#   $r | Group-Object Kind, Status | Select Count, Name      # what would change
#   $r = Repair-MigratedLinkHost -WrongHost 'cnsit.com' -CorrectBaseUrl 'https://dev.docs.cnsit.com'
#
# What it changes (only records listed in the migration logs, each re-read from Hudu first):
#   - Company notes and article bodies (rich text): links on the wrong host become host-free paths (/kba/..., /public_photos/...).
#   - Password and asset-password descriptions (plain text): the wrong host becomes CorrectBaseUrl.
#   - Flexible assets: the "ITGlue URL" / "ITGlue ID" fields are restored from the IT Glue object when the old link
#     rewrite replaced them with a Hudu link (the old rewrite only edited those two fields, which was inverted).
# Only links whose path belongs to a migrated record, or starts with /public_photos/ or an upload path, are changed, so links to
# a real website on the same host are left alone. Before/after values are saved to $MigrationLogs\LinkHostRepair-<time>.json.

if (-not (Get-Command -Name Get-HuduFieldKey -ErrorAction SilentlyContinue)) { . (Join-Path $PSScriptRoot 'Sync-HuduLayoutFields.ps1') }
if (-not (Get-Command -Name Set-HuduAssetFieldsMerged -ErrorAction SilentlyContinue)) { . (Join-Path (Split-Path $PSScriptRoot) 'Migration\Migration.Engine.ps1') }

function Get-MigratedHuduPathSet {
    # Paths of every record in the migration logs (from HuduObject.url / HuduCompanyObject.url).
    $set = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($v in 'MatchedCompanies', 'MatchedLocations', 'MatchedWebsites', 'MatchedConfigurations', 'MatchedContacts', 'MatchedAssets', 'MatchedArticles', 'MatchedPasswords', 'MatchedAssetPasswords') {
        foreach ($r in @(Get-Variable -Name $v -ValueOnly -ErrorAction SilentlyContinue)) {
            foreach ($u in @($r.HuduObject.url, $r.HuduCompanyObject.url)) {
                if ("$u" -match '^https?://[^/]+(/[^?#]*)') { $null = $set.Add($Matches[1].TrimEnd('/')) }
            }
        }
    }
    return ,$set   # comma: keep the HashSet (otherwise PowerShell unrolls it into an array, or $null when empty)
}

function Convert-WrongHostLinks {
    # Returns @{ Text; Count }. Mode Relative: https://wronghost/path -> /path. Mode Absolute: -> CorrectBaseUrl/path.
    param([AllowNull()][string]$Text, [string]$WrongHost, [string]$CorrectBaseUrl, [ValidateSet('Relative', 'Absolute')][string]$Mode, $PathSet)
    if ([string]::IsNullOrEmpty($Text)) { return [pscustomobject]@{ Text = $Text; Count = 0 } }
    $counter = @{ n = 0 }
    $pattern = '(?i)https?://' + [regex]::Escape($WrongHost) + '(/[^"''\s<>]*)'
    $new = [regex]::Replace($Text, $pattern, {
        param($m)
        $path = $m.Groups[1].Value
        $bare = ($path -split '[?#]')[0].TrimEnd('/')
        if ($PathSet.Contains($bare) -or $bare -match '^/(public_photos|uploads|rails/active_storage|file)/') {
            $counter.n++
            if ($Mode -eq 'Relative') { return $path } else { return $CorrectBaseUrl.TrimEnd('/') + $path }
        }
        return $m.Value
    })
    return [pscustomobject]@{ Text = $new; Count = $counter.n }
}

function Repair-MigratedLinkHost {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$WrongHost,
        [Parameter(Mandatory)][string]$CorrectBaseUrl,
        [switch]$DryRun
    )
    $idsOf = { param($list) @($list | ForEach-Object { "$($_.HuduID)" } | Where-Object { $_ -match '^\d+$' } | Select-Object -Unique) }
    $companyIds = & $idsOf $MatchedCompanies
    $articleIds = & $idsOf $MatchedArticles
    $passwordIds = & $idsOf (@($MatchedPasswords) + @($MatchedAssetPasswords))
    $assetRecs = @($MatchedAssets | Where-Object { "$($_.HuduID)" -match '^\d+$' -and $_.ITGObject })
    Write-Host "Migrated Hudu IDs: $($companyIds.Count) companies, $($articleIds.Count) articles, $($passwordIds.Count) passwords, $($assetRecs.Count) assets" -ForegroundColor Cyan

    # Bulk reads (a few paged list calls) instead of one call per record.
    $byId = { param($items) $h = @{}; foreach ($x in @($items)) { if ($x.id) { $h["$($x.id)"] = $x } }; $h }
    Write-Host 'Reading companies, articles, passwords and assets from Hudu (bulk)...' -ForegroundColor Cyan
    $allCompanies = if ($companyIds.Count) { & $byId (Get-HuduCompanies) } else { @{} }
    $allArticles = if ($articleIds.Count) { & $byId (Get-HuduArticles) } else { @{} }
    $allPasswords = if ($passwordIds.Count) { & $byId (Get-HuduPasswords) } else { @{} }
    $allAssets = if ($assetRecs.Count) { & $byId (Get-HuduAssets) } else { @{} }
    Write-Host "Read $($allCompanies.Count) companies, $($allArticles.Count) articles, $($allPasswords.Count) passwords, $($allAssets.Count) assets" -ForegroundColor Cyan

    # Paths that belong to migrated records: from the logs and from the live objects of the migrated IDs.
    $paths = Get-MigratedHuduPathSet
    foreach ($pair in @(@($allCompanies, $companyIds), @($allArticles, $articleIds), @($allPasswords, $passwordIds), @($allAssets, @($assetRecs | ForEach-Object { "$($_.HuduID)" })))) {
        foreach ($id in $pair[1]) { $u = $pair[0][$id].url; if ("$u" -match '^https?://[^/]+(/[^?#]*)') { $null = $paths.Add($Matches[1].TrimEnd('/')) } }
    }
    Write-Host "Migrated record paths known: $($paths.Count)" -ForegroundColor Cyan
    $results = [System.Collections.ArrayList]@()
    $fix = {
        param($text, $mode)
        Convert-WrongHostLinks -Text $text -WrongHost $WrongHost -CorrectBaseUrl $CorrectBaseUrl -Mode $mode -PathSet $paths
    }
    $add = {
        param($kind, $id, $name, $status, $count, $before, $after, $err)
        $null = $results.Add([pscustomobject]@{ Kind = $kind; HuduID = $id; Name = $name; Status = $status; Links = $count; Error = $err; Before = $before; After = $after })
        $color = switch ($status) { 'Fixed' { 'Green' } 'WouldFix' { 'Yellow' } 'Failed' { 'Red' } default { 'DarkGray' } }
        if ($status -ne 'Clean') { Write-Host "  [$kind] $name ($id): $status $(if ($count) { "($count links)" }) $err" -ForegroundColor $color }
    }

    # Companies (notes, rich text)
    Write-Host 'Companies...' -ForegroundColor Cyan
    foreach ($id in $companyIds) {
        $c = $allCompanies[$id]
        if (-not $c) { & $add 'Company' $id '' 'NotFound' 0 $null $null $null; continue }
        $r = & $fix $c.notes 'Relative'
        if ($r.Count -eq 0) { & $add 'Company' $id $c.name 'Clean' 0 $null $null $null; continue }
        if ($DryRun) { & $add 'Company' $id $c.name 'WouldFix' $r.Count $c.notes $r.Text $null; continue }
        $updated = $null; $err = 'Hudu returned nothing (see the HuduAPI error log)'
        try { $updated = Set-HuduCompany -Id $c.id -Notes $r.Text -ErrorAction Stop } catch { $err = $_.Exception.Message }
        if ($updated) { & $add 'Company' $id $c.name 'Fixed' $r.Count $c.notes $r.Text $null } else { & $add 'Company' $id $c.name 'Failed' $r.Count $c.notes $r.Text $err }
    }

    # Articles (content, rich text)
    Write-Host 'Articles...' -ForegroundColor Cyan
    foreach ($id in $articleIds) {
        $a = $allArticles[$id]
        if (-not $a) { & $add 'Article' $id '' 'NotFound' 0 $null $null $null; continue }
        $r = & $fix $a.content 'Relative'
        if ($r.Count -eq 0) { & $add 'Article' $id $a.name 'Clean' 0 $null $null $null; continue }
        if ($DryRun) { & $add 'Article' $id $a.name 'WouldFix' $r.Count $a.content $r.Text $null; continue }
        $updated = Set-HuduArticle -Id $a.id -Name $a.name -Content $r.Text
        if ($updated) { & $add 'Article' $id $a.name 'Fixed' $r.Count $a.content $r.Text $null }
        else { & $add 'Article' $id $a.name 'Failed' $r.Count $a.content $r.Text 'Hudu returned nothing (see the HuduAPI error log)' }
    }

    # Passwords and asset passwords (description, plain text)
    Write-Host 'Passwords...' -ForegroundColor Cyan
    foreach ($id in $passwordIds) {
        $p = $allPasswords[$id]
        if (-not $p) { & $add 'Password' $id '' 'NotFound' 0 $null $null $null; continue }
        $r = & $fix $p.description 'Absolute'
        if ($r.Count -eq 0) { & $add 'Password' $id $p.name 'Clean' 0 $null $null $null; continue }
        if ($DryRun) { & $add 'Password' $id $p.name 'WouldFix' $r.Count $p.description $r.Text $null; continue }
        $updated = $null; $err = 'Hudu returned nothing (see the HuduAPI error log)'
        try { $updated = Set-HuduPassword -Id $p.id -Description $r.Text -ErrorAction Stop } catch { $err = $_.Exception.Message }
        if ($updated) { & $add 'Password' $id $p.name 'Fixed' $r.Count $p.description $r.Text $null } else { & $add 'Password' $id $p.name 'Failed' $r.Count $p.description $r.Text $err }
    }

    # Flexible assets: identity fields overwritten with a Hudu link by the old rewrite
    Write-Host 'Assets (ITGlue URL / ITGlue ID fields)...' -ForegroundColor Cyan
    foreach ($rec in $assetRecs) {
        $asset = $allAssets["$($rec.HuduID)"]
        if (-not $asset) { & $add 'Asset' $rec.HuduID $rec.Name 'NotFound' 0 $null $null $null; continue }
        $want = [ordered]@{ 'ITGlue URL' = "$($rec.ITGObject.attributes.'resource-url')"; 'ITGlue ID' = "$($rec.ITGObject.id)" }
        $values = [ordered]@{}
        foreach ($label in $want.Keys) {
            $current = "$(Get-HuduAssetFieldValue -Asset $asset -Label $label)"
            if ($current -match [regex]::Escape($WrongHost) -or $current -match [regex]::Escape(([uri]$CorrectBaseUrl).Host)) { $values[$label] = $want[$label] }
        }
        if ($values.Count -eq 0) { & $add 'Asset' $asset.id $asset.name 'Clean' 0 $null $null $null; continue }
        $before = ($values.Keys | ForEach-Object { "$_ = $(Get-HuduAssetFieldValue -Asset $asset -Label $_)" }) -join '; '
        $after = ($values.Keys | ForEach-Object { "$_ = $($values[$_])" }) -join '; '
        if ($DryRun) { & $add 'Asset' $asset.id $asset.name 'WouldFix' $values.Count $before $after $null; continue }
        $updated = Set-HuduAssetFieldsMerged -Asset $asset -Values $values
        if ($updated) { & $add 'Asset' $asset.id $asset.name 'Fixed' $values.Count $before $after $null }
        else { & $add 'Asset' $asset.id $asset.name 'Failed' $values.Count $before $after 'Hudu returned nothing (see the HuduAPI error log)' }
    }

    if (-not $DryRun -and $MigrationLogs) {
        $file = Join-Path $MigrationLogs "LinkHostRepair-$(Get-Date -Format yyyyMMdd-HHmmss).json"
        $results | Where-Object Status -ne 'Clean' | ConvertTo-Json -Depth 5 | Out-File $file
        Write-Host "Before/after saved to $file" -ForegroundColor Cyan
    }
    $results | Group-Object Kind, Status | ForEach-Object { Write-Host ("{0,6}  {1}" -f $_.Count, $_.Name) }
    return $results
}

function Invoke-LinkHostRepairFromDryRun {
    <#
    Applies the results of Repair-MigratedLinkHost -DryRun without re-reading every record: only the WouldFix entries are
    written. Companies, articles and passwords are written from the dry run's After text. Assets are re-read (only the
    WouldFix ones) because the merged update needs the asset's current fields.
      $applied = Invoke-LinkHostRepairFromDryRun -DryRunResults $r
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)][array]$DryRunResults)
    $todo = @($DryRunResults | Where-Object Status -eq 'WouldFix')
    Write-Host "Writing $($todo.Count) records from the dry run" -ForegroundColor Cyan
    $out = [System.Collections.ArrayList]@()
    $i = 0
    foreach ($e in $todo) {
        $i++
        $updated = $null; $err = 'Hudu returned nothing (see the HuduAPI error log)'
        try {
            switch ($e.Kind) {
                'Company'  { $updated = Set-HuduCompany -Id ([int]$e.HuduID) -Notes $e.After -ErrorAction Stop }
                'Article'  { $updated = Set-HuduArticle -Id ([int]$e.HuduID) -Name $e.Name -Content $e.After -ErrorAction Stop }
                'Password' { $updated = Set-HuduPassword -Id ([int]$e.HuduID) -Description $e.After -ErrorAction Stop }
                'Asset' {
                    $rec = $MatchedAssets | Where-Object { "$($_.HuduID)" -eq "$($e.HuduID)" -and $_.ITGObject } | Select-Object -First 1
                    $asset = (Get-HuduAssets -Id ([int]$e.HuduID)) | Select-Object -First 1
                    if (-not $rec -or -not $asset) { $err = 'Asset or its migration record not found'; break }
                    $values = [ordered]@{}
                    foreach ($pair in ($e.After -split '; ')) {
                        $label = ($pair -split ' = ', 2)[0]
                        $values[$label] = if ($label -eq 'ITGlue URL') { "$($rec.ITGObject.attributes.'resource-url')" } else { "$($rec.ITGObject.id)" }
                    }
                    $updated = Set-HuduAssetFieldsMerged -Asset $asset -Values $values
                }
            }
        } catch { $err = $_.Exception.Message }
        $status = if ($updated) { 'Fixed' } else { 'Failed' }
        $null = $out.Add([pscustomobject]@{ Kind = $e.Kind; HuduID = $e.HuduID; Name = $e.Name; Status = $status; Links = $e.Links; Error = $(if ($updated) { $null } else { $err }); Before = $e.Before; After = $e.After })
        Write-Host ("  [{0}/{1}] [{2}] {3} ({4}): {5} {6}" -f $i, $todo.Count, $e.Kind, $e.Name, $e.HuduID, $status, $(if (-not $updated) { $err })) -ForegroundColor $(if ($updated) { 'Green' } else { 'Red' })
    }
    if ($MigrationLogs) {
        $file = Join-Path $MigrationLogs "LinkHostRepair-$(Get-Date -Format yyyyMMdd-HHmmss).json"
        $out | ConvertTo-Json -Depth 5 | Out-File $file
        Write-Host "Before/after saved to $file" -ForegroundColor Cyan
    }
    $out | Group-Object Kind, Status | ForEach-Object { Write-Host ("{0,6}  {1}" -f $_.Count, $_.Name) }
    return $out
}
