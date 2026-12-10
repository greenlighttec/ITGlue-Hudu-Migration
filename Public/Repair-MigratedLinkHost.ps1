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
    return $set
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
    $paths = Get-MigratedHuduPathSet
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
    foreach ($id in @($MatchedCompanies | ForEach-Object { $_.HuduID } | Where-Object { "$_" -match '^\d+$' } | Select-Object -Unique)) {
        $c = (Get-HuduCompanies -Id ([int]$id)) | Select-Object -First 1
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
    foreach ($id in @($MatchedArticles | ForEach-Object { $_.HuduID } | Where-Object { "$_" -match '^\d+$' } | Select-Object -Unique)) {
        $a = Get-HuduArticles -Id ([int]$id); $a = $a.article ?? $a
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
    $pwIds = @(@($MatchedPasswords) + @($MatchedAssetPasswords) | ForEach-Object { $_.HuduID } | Where-Object { "$_" -match '^\d+$' } | Select-Object -Unique)
    foreach ($id in $pwIds) {
        $p = Get-HuduPasswords -Id ([int]$id); $p = $p.asset_password ?? $p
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
    foreach ($rec in @($MatchedAssets | Where-Object { "$($_.HuduID)" -match '^\d+$' -and $_.ITGObject })) {
        $asset = (Get-HuduAssets -Id ([int]$rec.HuduID)) | Select-Object -First 1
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
