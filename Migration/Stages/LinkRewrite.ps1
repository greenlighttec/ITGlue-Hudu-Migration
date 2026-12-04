# Stage: LinkRewrite. Replaces IT Glue links with Hudu links in articles, asset content fields, password descriptions and
# company notes, then rewrites links to hosted images. Body is the previous script's link replacement step.

function Invoke-StageLinkRewrite {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    foreach ($s in @('Companies', 'Assets', 'AssetPasswords', 'Passwords', 'Articles', 'Configurations')) { $null = Get-MigrationState -Name $s }
    $MatchedArticles = Get-MigrationState -Name Articles
    $MigrationLogs = $Context.LogsPath
    $UpdateArticles = (Get-HuduArticles | Where-Object {$_.content -like "*$ITGURL*"})
    $UpdateAssets = $MatchedAssets | Where-Object {$_.HuduObject.fields.value -like "*$ITGURL*"}
    $UpdatePasswords = $MatchedPasswords | Where-Object {$_.HuduObject.description -like "*$ITGURL*"}
    $UpdateAssetPasswords = $MatchedAssetPasswords | Where-Object {$_.ITGObject.attributes.notes -like "*$ITGURL*"}
    $UpdateCompanyNotes = $MatchedCompanies | Where-Object {$_.HuduCompanyObject.notes -like "*$ITGURL*"}


    # Articles
    $articlesUpdated = @()
    foreach ($articleFound in $UpdateArticles) {
        if ($NewContent = Update-StringWithCaptureGroups -inputString $articleFound.content -pattern $RichRegexPatternToMatchSansAssets -type "rich") {
            $NewContent = Update-StringWithCaptureGroups -inputString $NewContent -pattern $RichRegexPatternToMatchWithAssets -type "rich"
    	$NewContent = Update-StringWithCaptureGroups -inputString $NewContent -pattern $RichDocLocatorUrlPatternToMatch -type "rich"
     	$NewContent = Update-StringWithCaptureGroups -inputString $NewContent -pattern $RichDocLocatorRelativeURLPatternToMatch -type "rich"
            Write-Host "Updating Article $($articleFound.name) with replaced Content" -ForegroundColor 'Green'
    	try {
            $ArticlePost = Set-HuduArticle -Name $articleFound.name -id $articleFound.id -Content $NewContent -ErrorAction Stop
            $articlesUpdated = $articlesUpdated + @{"status" = "replaced"; "original_article" = $articleFound; "updated_article" = $ArticlePost}
    	} catch { $articlesUpdated = $articlesUpdated + @{"status" = "failed"; "original_article" = $articleFound; "attempted_changes" = $newContent} }
            }
        else {
            Write-Warning "Article $($articleFound.id) found ITGlue URL but didn't match"
            $articlesUpdated = $articlesUpdated + @{"status" = "clean"; "original_article" = $articleFound}
        }
    }

    $articlesUpdated | ConvertTo-Json -depth 100 |Out-file "$MigrationLogs\ReplacedArticlesURL.json"

    # Assets
    # Rewrites IT Glue links inside content fields. The ITGlue URL / ID / date fields are source references and are left as-is.
    $ITGlueReferenceFieldKeys = @('itglue_url', 'itglue_id', 'imported_from_itglue', 'itg_date_created', 'itg_date_last_updated')
    $assetsUpdated = @()
    foreach ($assetFound in $UpdateAssets.HuduObject) {
        $originalAsset = $assetFound
        $replacedStatus = 'clean'
        $customFields = @()
        $AssetPost = $null

        foreach ($field in $assetFound.fields) {
            $fieldLabel = "$($field.label ?? $field.caption)"
            $fieldKey = ($fieldLabel.Trim().ToLowerInvariant() -replace '[\s_]+', '_')
            $fieldValue = $field.value

            if ($fieldKey -notin $ITGlueReferenceFieldKeys -and $fieldValue -is [string] -and $fieldValue -like "*$ITGURL*") {
                # HTML content gets <a> replacements; plain text gets bare URLs.
                if ($fieldValue -match '<[a-zA-Z/][^>]*>') {
                    $NewContent = Update-StringWithCaptureGroups -inputString $fieldValue -pattern $RichRegexPatternToMatchSansAssets -type "rich"
                    $NewContent = Update-StringWithCaptureGroups -inputString $NewContent -pattern $RichRegexPatternToMatchWithAssets -type "rich"
                } else {
                    $NewContent = Update-StringWithCaptureGroups -inputString $fieldValue -pattern $TextRegexPatternToMatchSansAssets -type "plain"
                    $NewContent = Update-StringWithCaptureGroups -inputString $NewContent -pattern $TextRegexPatternToMatchWithAssets -type "plain"
                }

                if ($NewContent -and $NewContent -ne $fieldValue) {
                    Write-Host "Replacing IT Glue links in asset $($assetFound.name) field $fieldLabel" -ForegroundColor 'Green'
                    $fieldValue = $NewContent
                    $replacedStatus = 'replaced'
                }
            }
            if (-not [string]::IsNullOrWhiteSpace($fieldLabel) -and $null -ne $fieldValue -and "$fieldValue" -ne '') {
                $customFields += @{ $fieldLabel = $fieldValue }
            }
        }

        if ($replacedStatus -eq 'replaced') {
            Write-Host "Updating Asset $($assetFound.name)" -ForegroundColor 'Green'
            try {
                $AssetPost = Set-HuduAsset -asset_id $assetFound.id -name $assetFound.name -company_id $assetFound.company_id -asset_layout_id $assetFound.asset_layout_id -fields $customFields -ErrorAction Stop
                if (-not $AssetPost) { $replacedStatus = 'failed' }
            } catch {
                $replacedStatus = 'failed'
                Write-Host "Failed to update links in asset $($assetFound.name): $($_.Exception.Message)" -ForegroundColor Red
            }
        }

        $assetsUpdated += @{
            status         = $replacedStatus
            original_asset = $originalAsset
            updated_asset  = $AssetPost.asset
        }
    }

    $assetsUpdated | ConvertTo-Json -depth 100 |Out-file "$MigrationLogs\ReplacedAssetsURL.json"

    # Passwords
    $passwordsUpdated = @()
    foreach ($passwordFound in $UpdatePasswords.HuduObject) {
        $NewContent = Update-StringWithCaptureGroups -inputString $passwordFound.description -pattern $TextRegexPatternToMatchSansAssets -type "plain"
        $NewContent = Update-StringWithCaptureGroups -inputString $NewContent -pattern $TextRegexPatternToMatchWithAssets -type "plain"
        if ($NewContent) {
            Write-Host "Updating Password $($passwordFound.name) with updated description" -ForegroundColor 'Green'
            $passwordsUpdated = $passwordsUpdated + @{"original_password" = $passwordFound; "updated_password" = (Set-HuduPassword -id $passwordFound.id -Description $NewContent).asset_password}
        }
    }
    $passwordsUpdated | ConvertTo-Json -depth 100 |Out-file "$MigrationLogs\ReplacedPasswordsURL.json"

    # Asset Passwords
    # Passwords migrated "Into Asset" are stored as asset field values, not as separate Hudu passwords, and their HuduID is the
    # asset's ID. The previous loop looked those IDs up as password IDs and could overwrite an unrelated password's description.
    # Links inside the asset fields are already handled by the Assets block above.
    $assetPasswordsUpdated = @()
    if (@($UpdateAssetPasswords).Count -gt 0) {
        Write-Host "$(@($UpdateAssetPasswords).Count) embedded asset password(s) have IT Glue links in their IT Glue notes; those notes are not migrated as separate Hudu passwords, nothing to rewrite." -ForegroundColor DarkGray
    }
    $assetPasswordsUpdated | ConvertTo-Json -depth 100 |Out-file "$MigrationLogs\ReplacedAssetPasswordsURL.json"

    # Company Notes
    $companyNotesUpdated = @()
    foreach ($companyFound in $UpdateCompanyNotes.HuduCompanyObject) {
        $NewContent = Update-StringWithCaptureGroups -inputString $companyFound.notes -pattern $RichRegexPatternToMatchSansAssets -type "rich"
        $NewContent = Update-StringWithCaptureGroups -inputString $NewContent -pattern $RichRegexPatternToMatchWithAssets -type "rich"
        if ($NewContent) {
            Write-Host "Updating Company $($companyFound.name) with updated notes" -ForegroundColor 'Green'
            $companyNotesUpdated = $companyNotesUpdated + @{"original_company" = $companyFound; "updated_company" = (Set-HuduCompany -id $companyFound.id -Notes $NewContent).company}
        }

    }
    $companyNotesUpdated | ConvertTo-Json -depth 100 |Out-file "$MigrationLogs\ReplacedCompaniesURL.json"

    Write-Host "Replacing links to hosted public photos in Hudu Articles"
    if (-not $(get-command -name Set-HuduImageAnchorsReplaced -ErrorAction SilentlyContinue)){. $global:MigrationRoot\Public\Set-HuduImageAnchorsReplaced.ps1}
    . $global:MigrationRoot\Public\Replace-HardCodedImages.ps1

    Get-AllHuduHostedImageAnchorsReplaced -allhuduArticles $(get-huduarticles)
    $Result.Updated = @($articlesUpdated | Where-Object { $_.status -eq 'replaced' }).Count + @($assetsUpdated | Where-Object { $_.status -eq 'replaced' }).Count + @($passwordsUpdated).Count + @($companyNotesUpdated).Count
    $Result.Failed = @($articlesUpdated | Where-Object { $_.status -eq 'failed' }).Count + @($assetsUpdated | Where-Object { $_.status -eq 'failed' }).Count
}

Register-MigrationStage -Number 110 -Name LinkRewrite -Function Invoke-StageLinkRewrite -Requires @('Companies') -Description 'Rewrite IT Glue links to Hudu links'
