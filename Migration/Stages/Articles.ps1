# Stage: ArticleStubs. Creates an empty Hudu article per IT Glue document (bodies are written by ArticleContent),
# so links between documents can be resolved. Documents that already have a Hudu article from an earlier run are kept.

function Invoke-StageArticleStubs {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $previous = Get-MigrationState -Name ArticleBase
    $previousById = @{}; foreach ($r in $previous) { $previousById["$($r.ITGID)"] = $r }
    $companies = Get-MigrationState -Name Companies -Required
    $companyByName = @{}; foreach ($c in $companies) { $companyByName["$($c.CompanyName)"] = $c }
    $scope = Get-MigrationScopeIds -Context $Context

    $globalFolder = $null
    if ($true -ne $Context.Settings['PlaceInternalDocsInInternalCompany'] -and "$($Context.Settings['GlobalKBFolder'])" -in @('y', 'yes')) {
        $globalFolder = Get-HuduFolders -name $Context.Settings['InternalCompany'] | Select-Object -First 1
        if (-not $globalFolder) { $globalFolder = (New-HuduFolder -Name $Context.Settings['InternalCompany']).folder }
    }

    $export = $Context.Settings['ITGLueExportPath']
    $docs = @(Import-Csv -LiteralPath (Join-Path $export 'documents.csv'))
    $docsPath = Join-Path $export 'Documents'
    $files = Get-ChildItem -Path $docsPath -Recurse -ErrorAction SilentlyContinue

    # Filter: scope and -CompanyITGIds via the document's company, -ITGIds by document id.
    $docs = @($docs | Where-Object {
        $c = $companyByName["$($_.organization)"]
        ($null -eq $scope -or ($c -and "$($c.ITGID)" -in $scope)) -and
        ($Context.Filter.CompanyITGIds.Count -eq 0 -or ($c -and "$($c.ITGID)" -in $Context.Filter.CompanyITGIds)) -and
        ($Context.Filter.ITGIds.Count -eq 0 -or "$($_.id)" -in $Context.Filter.ITGIds)
    })

    $records = [System.Collections.ArrayList]@()
    foreach ($doc in $docs) {
        $prev = $previousById["$($doc.id)"]
        if ((Get-HuduIdFromRecord $prev) -and $Context.Mode -ne 'Repair') { Add-StageCount $Result Matched; continue }
        if ((Get-HuduIdFromRecord $prev) -and $Context.Mode -eq 'Repair') { continue }
        $stub = Start-ArticleStubs -Document $doc -Files $files -ITGDocumentsPath $docsPath -MatchedCompanies $companies -GlobalKBFolder $globalFolder `
            -IncludeIgnoredFirstArticleDirectory:([bool]$Context.Settings['IncludeIgnoredFirstArticleDirectory']) -PlaceInternalDocsInInternalCompany:([bool]$Context.Settings['PlaceInternalDocsInInternalCompany'])
        if ($stub) { Add-StageCount $Result Created; $null = $records.Add($stub) }
        else {
            Add-StageCount $Result Failed
            Add-MigrationManualAction -Type 'Article - not created' -Name $doc.name -Company $doc.organization -Notes 'Document folder/HTML not found in the export, company not matched, or Hudu rejected the article' -Action 'Migrate this document manually or fix and re-run ArticleStubs with -Mode Repair' -Data $doc.locator -Result $Result
        }
    }
    $base = Merge-MigrationRecords -Existing $previous -Updates $records
    Save-MigrationState -Name ArticleBase -Value $base
    # Articles.json (used by ArticleContent and link rewriting) = every stub, with content status kept where it exists.
    $withContent = Get-MigrationState -Name Articles -Reload
    Save-MigrationState -Name Articles -Value (Merge-MigrationRecords -Existing $base -Updates $withContent)
}

Register-MigrationStage -Number 80 -Name ArticleStubs -Function Invoke-StageArticleStubs -Requires @('Companies') -Produces @('ArticleBase') -EnabledSetting ImportArticles -Description 'Create article stubs from IT Glue documents'
