# Stage: ArticleContent. Fills article bodies from the IT Glue export HTML and uploads embedded images.
# Body below is the previous script's per-article content step (Windows only: uses the HTMLFile COM object).

function Update-MigratedArticleContent {
    # -ReturnHtml: build the body (images are still uploaded) and return it instead of writing it to Hudu.
    param([Parameter(Mandatory)]$Article, [switch]$ReturnHtml)
    $page_out = ''
    $imagePath = $null
    $imageUploadFailed = $false
	    
    # Check for attachments
    $attachdir = $Attachfiles | Where-Object { $_.PSIsContainer -eq $true -and $_.Name -match $Article.ITGID }
    if ($Attachdir) {
        $InFile = ''
        $html = ''
        $rawsource = ''
    }


    Write-Host "Starting $($Article.Name) in $($Article.Company.CompanyName)" -ForegroundColor Green
				
    $InFile = $Article.FullPath
				
    $html = New-Object -ComObject "HTMLFile"
    $rawsource = Get-Content -encoding UTF8 -LiteralPath $InFile -Raw
    if ($rawsource.Length -gt 0) {
        $source = [regex]::replace($rawsource , '\xa0+', ' ')
        $src = [System.Text.Encoding]::Unicode.GetBytes($source)
        $html.write($src)
        $images = @($html.Images)

        foreach ($imageObject in $images) {
            # Reset per image so values from the previous image (or article) are never reused.
            $fullImgUrl = $null; $fullImgPath = $null; $tnImgUrl = $null; $tnImgPath = $null; $imagePath = $null; $foundFile = $null
            if (($imageObject.src -notmatch '^http[s]?://') -or ($imageObject.src -match [regex]::Escape($ITGURL))) {
                $script:HasImages = $true
                $imgHTML = $imageObject.outerHTML
                Write-Host "Processing HTML: $imgHTML"
                if ($imageObject.src -match [regex]::Escape($ITGURL)) {
                    $matchedImage = Update-StringWithCaptureGroups -inputString $imgHTML -type 'img' -pattern $ImgRegexPatternToMatch
                    if ($matchedImage) {
                        $tnImgUrl = $matchedImage.url
                        $tnImgPath = $matchedImage.path
                    } else {
                        $tnImgUrl = $imageObject.src
                        $tnImgPath = $imageObject.src
                    }
                }
                else {
                    $basepath = Split-Path $InFile
                    
                    if ($fullImgUrl = $imgHTML.split('data-src-original="')[1]) {$fullImgUrl = $fullImgUrl.split('"')[0] }
                    $tnImgUrl = $imgHTML.split('src="')[1].split('"')[0]
                    if ($fullImgUrl) {$fullImgPath = Join-Path -Path $basepath -ChildPath $fullImgUrl.replace('/','\')}
                    $tnImgPath = Join-Path -Path $basepath -ChildPath $tnImgUrl.replace('/','\')
                }
                
                Write-Host "Processing IMG: $tnImgPath"
                
                # Some logic to test for the original data source being specified vs the thumbnail. Grab the Thumbnail or final source.
                if ($fullImgUrl -and ($foundFile = Get-Item -LiteralPath "$fullImgPath" -ErrorAction SilentlyContinue)) {
                    $imagePath = $foundFile.FullName
                } elseif ($tnImgUrl -and ($foundFile = Get-Item -LiteralPath "$tnImgPath" -ErrorAction SilentlyContinue)) {
                    $imagePath = $foundFile.FullName
                } else { 
                    Remove-Variable -Name imagePath -ErrorAction SilentlyContinue
                    Remove-Variable -Name foundFile -ErrorAction SilentlyContinue
                    Write-Warning "Unable to validate image file."
                    $ManualLog = [PSCustomObject]@{
                            Document_Name = $Article.Name
                            Company_Name  = $Article.Company.CompanyName
                            HuduID        = $Article.HuduID
                            Type          = "Article - Image"
                            Field_Name    = "Image"
                            Notes         = 'Missing image, file not found'
                            Action        = "Neither $fullImgPath or $tnImgPath were found, validate the images exist in the export, or retrieve them from ITGlue directly"
                            Data          = "$InFile"
                            Hudu_URL      = $Article.HuduObject.url
                            ITG_URL       = "$ITGURL/$($Article.ITGLocator)"
                    }
                    $null = $ManualActions.add($ManualLog)
                    continue
            }
            # Test the path to ensure that a file extension exists, if no file extension we get problems later on. We rename it if there's no ext.
            if ($imagePath -and (Test-Path -LiteralPath $imagePath -ErrorAction SilentlyContinue)) {
                write-verbose "File present at purported image path: $imagePath... checking for image..."

                    $imageType = Invoke-ImageTest $imagePath
                    if ($imageType) {
                        write-verbose "$imagePath appears to contain image... normalizing..."
                        $imageInfo = Normalize-And-ConvertImage -InputPath $imagePath
                        write-verbose "$imagePath => $($imageInfo.FinalPath)"

                        $imagePath = $imageInfo.FinalPath ?? $imagePath
                        $OriginalFullImagePath = $imageInfo.Original

                        write-verbose "Uploading new/copied ITGlue image $OriginalFullImagePath => $imagePath"
                        try {
                            $UploadImage = New-HuduPublicPhoto -FilePath $imagePath.ToLower() -record_id $Article.HuduID -record_type 'Article'
                            $ImageMap["$OriginalFullImagePath"] = "$($UploadImage.public_photo.url)"
                        } catch {
            # issue during Upload
                            $ManualLog = [PSCustomObject]@{
                                Document_Name = $Article.Name
                                Type          = "Article - Image"
                                Company_Name  = $Article.Company.CompanyName
                                HuduID        = $Article.HuduID
                                Field_Name    = "Image"
                                Action        = "Failed to upload image to Hudu, manually upload and update the article with the new image URL"
                                Notes         = 'Failed to upload image to Hudu'
                                Data          = $_
                                Hudu_URL      = $Article.HuduObject.url
				                        ITG_URL       = "$ITGURL/$($Article.ITGLocator)"
                            }
                            Write-ErrorObjectsToFile -ErrorObject $ManualLog -name "image-upload-err-$($imageInfo.basename)"
                            $null = $ManualActions.add($ManualLog)
                            $imageUploadFailed = $true
                            continue
                        }
                        try {                                    
                            # Keep only the path: Hudu returns the url on its own configured host, which can differ from
                            # the host the script talks to, so replacing $HuduBaseDomain alone can leave a wrong absolute url.
                            $photoUrl = [string]$UploadImage.public_photo.url
                            if (-not $photoUrl) { throw "Hudu returned no url for the uploaded photo." }
                            $NewImageURL = if ($photoUrl -match '^https?://') { ([uri]$photoUrl).PathAndQuery } else { $photoUrl }

                            # Update the <img> tag src
                            $imageObject.src = [string]$NewImageURL
                            Write-Host "Setting <img>.src to: $NewImageURL"

                            # The <a> around the image is deliberately not modified: changing it through the HTMLFile document
                            # produced blank article bodies on a retry. The original script's lookup for that <a> compared the
                            # <img>'s innerHTML (always empty) to its outerHTML, so it never matched and never changed it.
                        } catch {
            # issue during HTML replace / parse
                            $ManualLog = [PSCustomObject]@{
                                Document_Name = $Article.Name
                                Type          = "Article - Image"
                                Company_Name  = $Article.Company.CompanyName
                                HuduID        = $Article.HuduID
                                Field_Name    = "Image"
                                Notes         = "Issue encountered during HTML image replacement."
                                Action        = "Manually update the article with the new image URL"
                                Data          = "New image URL: $NewImageURL; Error: $_"
                                Hudu_URL      = $Article.HuduObject.url
				                        ITG_URL       = "$ITGURL/$($Article.ITGLocator)"
                            }
                            Write-ErrorObjectsToFile -ErrorObject $ManualLog -name "image-err-$($imageInfo.basename)"
                            $null = $ManualActions.add($ManualLog)
                            $imageUploadFailed = $true
                        }
                    } else {
            # image not detected by imagemagick
                        $ManualLog = [PSCustomObject]@{
                            Document_Name = $Article.Name
                            Company_Name  = $Article.Company.CompanyName
                            HuduID        = $Article.HuduID
                            Type          = "Article - Image"
                            Field_Name    = "Image"
                            Notes         = 'Image Not Detected'
                            Action        = "$imagePath not detected as image, validate the identified file is an image, or imagemagick modules are loaded"        
                            Data          = "$InFile"
                            Hudu_URL      = $Article.HuduObject.url
				                    ITG_URL       = "$ITGURL/$($Article.ITGLocator)"
                        }
                        Write-ErrorObjectsToFile -ErrorObject $ManualLog -name "image-nd-$($imagePath)"
                        $null = $ManualActions.add($ManualLog)

                    }
                }
            }
        }
    
        $page_Source = $html.documentelement.outerhtml
        $page_out = [regex]::replace($page_Source , '\xa0+', ' ')
                
    }

    if ($page_out -eq '') {
        $page_out = 'Empty Document in IT Glue Export - Please Check IT Glue'
    }

    if ($ReturnHtml) { return $page_out }

    # Never replace an article with a body that has no text and no images.
    $visibleText = ([regex]::Replace(([regex]::Replace($page_out, '(?is)<(script|style|head)[^>]*>.*?</\1>', '')), '<[^>]+>', '') -replace '&nbsp;|\s', '')
    if ($visibleText.Length -eq 0 -and $page_out -notmatch '(?i)<img\b') {
        $Article.Imported = 'Content-Failed'
        Write-Host "$($Article.name): rebuilt body has no text or images ($($page_out.Length) chars); not written to Hudu. Inspect it with -ReturnHtml." -ForegroundColor Red
        return
    }
			
				
    $articleUsesGlobalKB = if ($null -ne $Article.PSObject.Properties['IsGlobalKBArticle']) {
        [bool]$Article.IsGlobalKBArticle
    } else {
        [bool]($Article.company.InternalCompany -and -not $PlaceInternalDocsInInternalCompany)
    }

    if (-not $articleUsesGlobalKB) {
        $ArticleSplat = @{
            article_id = $Article.HuduID
            name       = $Article.name
            content    = $page_out
            company_id = $Article.company.HuduID                   
        }	
    } else {
        $ArticleSplat = @{
            article_id = $Article.HuduID
            name       = $Article.name
            content    = $page_out
        }	
    }
				
    $updatedArticle = Set-HuduArticle @ArticleSplat
    if (-not $updatedArticle) {
        $Article.Imported = 'Content-Failed'
        Write-Host "$($Article.name): writing the article body to Hudu failed (article $($Article.HuduID)). Hudu's reason is in the HuduAPI error log (files named _api_v1_articles_...)." -ForegroundColor Red
        return
    }
    # The body is written either way; an article with an image Hudu did not accept is kept for menu option 3.
    if ($imageUploadFailed) {
        $Article.Imported = 'Content-Images-Failed'
        Write-Host "$($Article.name): body written, but one or more images were not uploaded; menu option 3 redoes this article." -ForegroundColor Yellow
        return
    }
    Write-Host "$($Article.name) completed" -ForegroundColor Green
		
    $Article.Imported = "Created-By-Script"
}

function Invoke-StageArticleContent {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    if (-not $IsWindows) { throw "Article content needs Windows (it uses the HTMLFile COM object to parse the export HTML)." }
    # Every stub (ArticleBase.json), with the content status from earlier ArticleContent runs (Articles.json) where it exists.
    $base = Get-MigrationState -Name ArticleBase -Required -Reload
    $articles = Merge-MigrationRecords -Existing $base -Updates (Get-MigrationState -Name Articles -Reload)
    $global:ImageMap = $global:ImageMap ?? @{}
    $global:Attachfiles = Get-ChildItem (Join-Path $Context.Settings['ITGLueExportPath'] 'attachments\documents') -Recurse -ErrorAction SilentlyContinue
    $Attachfiles = $global:Attachfiles

    $todo = @($articles | Where-Object { Get-HuduIdFromRecord $_ })
    $todo = @((Select-MigrationItems -Context $Context -Items @($todo | ForEach-Object { [pscustomobject]@{ id = $_.ITGID; Record = $_; attributes = [pscustomobject]@{ 'organization-id' = $_.Company.ITGID } } })) | ForEach-Object { $_.Record })
    # Repair: failed bodies and bodies with failed images. Explicit item IDs (menu option 2): those articles, even if done.
    $todo = @($todo | Where-Object {
        if ($Context.Mode -eq 'Repair') { $_.Imported -in @('Content-Failed', 'Content-Images-Failed', 'Stub-Created') }
        elseif ($Context.Filter.ITGIds.Count -gt 0) { $true }
        else { $_.Imported -ne 'Created-By-Script' }
    })
    Write-Host "Article bodies to write: $($todo.Count)" -ForegroundColor Cyan
    foreach ($article in $todo) {
        try { Update-MigratedArticleContent -Article $article } catch { $article.Imported = 'Content-Failed'; Write-Host "  $($article.Name): $($_.Exception.Message)" -ForegroundColor Red }
        if ($article.Imported -eq 'Created-By-Script') { Add-StageCount $Result Updated }
        elseif ($article.Imported -eq 'Content-Images-Failed') {
            Add-StageCount $Result Failed
            Add-MigrationManualAction -Type 'Article - images failed' -Name $article.Name -Company $article.Company.CompanyName -HuduID $article.HuduID -Notes 'Body written; one or more images were not accepted by Hudu (see the Article - Image entries)' -Action 'Fix the upload limit in Hudu, then use menu option 3 (Fix failed items)' -HuduUrl $article.HuduObject.url -Result $Result
        }
        else {
            Add-StageCount $Result Failed
            Add-MigrationManualAction -Type 'Article - content failed' -Name $article.Name -Company $article.Company.CompanyName -HuduID $article.HuduID -Notes 'Article body could not be written' -Action 'Use menu option 3 (Fix failed items)' -HuduUrl $article.HuduObject.url -Result $Result
        }
    }
    Save-MigrationState -Name Articles -Value $articles
}

Register-MigrationStage -Number 90 -Name ArticleContent -Function Invoke-StageArticleContent -Requires @('ArticleBase') -Produces @('Articles') -EnabledSetting ImportArticles -Description 'Write article bodies and images'
