BeforeAll {
    . (Join-Path $PSScriptRoot 'TestHelpers.ps1')
    $repo = Split-Path -Parent $PSScriptRoot
    . (Join-Path $repo 'Public/Repair-HuduAssetPopulation.ps1')
    foreach ($f in 'Companies', 'Websites', 'Passwords', 'Assets') { . (Join-Path $repo "Migration/Stages/$f.ps1") }
    foreach ($n in 'Get-ITGluePasswords', 'Set-MigrationScope', 'Select-ObjectFromList', 'Find-MigratedItem', 'Get-CastIfNumeric') {
        if (-not (Get-Command $n -ErrorAction SilentlyContinue)) { Set-Item "function:global:$n" -Value { param([Parameter(ValueFromRemainingArguments)]$r) $null } }
    }
}

Describe 'Stages with mocked APIs' {
    BeforeEach {
        foreach ($e in $global:MigrationStateMap.Values) { Remove-Variable -Name $e.Variable -Scope Global -ErrorAction SilentlyContinue }
        $global:ITGFetchCache = @{}
        $script:export = Join-Path $TestDrive ([guid]::NewGuid().Guid); $null = New-Item -ItemType Directory $script:export
        "id,name,quick_notes,alert`n100,Acme,hello,`n200,Beta,,watch out" | Set-Content (Join-Path $script:export 'organizations.csv')
        "id,password,otp_secret`n900,s3cret,`n901,,`n" | Set-Content (Join-Path $script:export 'passwords.csv')
        $script:ctx = New-MigrationContext -LogsPath (Join-Path $script:export 'logs') -Settings @{
            ITGLueExportPath = $script:export; InternalCompany = 'Acme'; ImportCompanies = $true; ImportDomains = $true; DisableWebsiteMonitoring = $true
            ImportPasswords = $true; AllowEmptyPasswords = $true; ImportFlexibleAssets = $true
        }
        $script:result = New-StageResult -Name T
    }

    It 'Companies: matches by name, creates the rest with notes and alert' {
        $global:ITGFetchCache['Organizations'] = @((New-TestITGItem -Id '100' -Name 'Acme'), (New-TestITGItem -Id '200' -Name 'Beta'))
        $global:ITGFetchCache['Locations'] = @()
        Mock Get-HuduCompanies { @([pscustomobject]@{ id = 10; name = 'Acme' }) }
        Mock New-HuduCompany { [pscustomobject]@{ company = [pscustomobject]@{ id = 20; name = $Name; notes = $Notes } } }
        Invoke-StageCompanies -Context $script:ctx -Result $script:result
        $c = Get-MigrationState -Name Companies
        ($c | Where-Object ITGID -eq '100').HuduID | Should -Be 10
        ($c | Where-Object ITGID -eq '100').InternalCompany | Should -BeTrue
        ($c | Where-Object ITGID -eq '200').Imported | Should -Be 'Created-By-Script'
        Should -Invoke New-HuduCompany -Times 1 -ParameterFilter { $Notes -like "*callout-warning*watch out*" }
        $script:result.Created | Should -Be 1; $script:result.Matched | Should -Be 1
    }

    It 'Companies: a filtered run keeps the other saved companies' {
        Save-MigrationState -Name Companies -Value @([pscustomobject]@{ ITGID = '100'; HuduID = 10; CompanyName = 'Acme'; InternalCompany = $true; Imported = 'Pre-Existing' })
        $global:ITGFetchCache['Organizations'] = @((New-TestITGItem -Id '100' -Name 'Acme'), (New-TestITGItem -Id '200' -Name 'Beta'))
        $global:ITGFetchCache['Locations'] = @()
        $script:ctx.Filter.ITGIds = @('200')
        Mock Get-HuduCompanies { @([pscustomobject]@{ id = 10; name = 'Acme' }, [pscustomobject]@{ id = 20; name = 'Beta' }) }
        Invoke-StageCompanies -Context $script:ctx -Result $script:result
        $saved = @(Get-MigrationState -Name Companies)
        ($saved.ITGID -join ',') | Should -Be '100,200'
        $script:result.Matched | Should -Be 1
    }

    It 'Websites: matches URL+company, creates missing, skips items without a company' {
        Save-MigrationState -Name Companies -Value @([pscustomobject]@{ ITGID = '100'; HuduID = 10 })
        $global:ITGFetchCache['Domains'] = @((New-TestITGItem -Id '1' -Name 'acme.com'), (New-TestITGItem -Id '2' -Name 'new.com'), (New-TestITGItem -Id '3' -Name 'x.com' -OrgId '999'))
        Mock Get-HuduWebsites { @([pscustomobject]@{ id = 7; name = 'https://acme.com'; company_id = 10 }) }
        Mock New-HuduWebsite { [pscustomobject]@{ website = [pscustomobject]@{ id = 8; name = $Name } } }
        Invoke-StageWebsites -Context $script:ctx -Result $script:result
        $w = Get-MigrationState -Name Websites
        ($w | Where-Object ITGID -eq '1').HuduID | Should -Be 7
        ($w | Where-Object ITGID -eq '2').HuduID | Should -Be 8
        ($w | Where-Object ITGID -eq '3').Imported | Should -Be 'Skipped-No-Company'
    }

    It 'Passwords: matches name+username, creates with CSV value, placeholder for empty, relates domain passwords' {
        Save-MigrationState -Name Companies -Value @([pscustomobject]@{ ITGID = '100'; HuduID = 10 })
        Save-MigrationState -Name Websites -Value @([pscustomobject]@{ ITGID = '55'; HuduID = 77 })
        $global:ITGFetchCache['Passwords'] = @(
            (New-TestITGItem -Id '899' -Name 'Existing' -Extra @{ username = 'u' })
            (New-TestITGItem -Id '900' -Name 'Domain pw' -Extra @{ username = 'd'; 'resource-type' = 'domains'; 'resource-id' = '55' })
            (New-TestITGItem -Id '901' -Name 'Vaulted' -Extra @{ username = 'v' })
        )
        Mock Get-HuduPasswords { @([pscustomobject]@{ id = 1; name = 'Existing'; username = 'u' }) }
        $script:pw = [System.Collections.ArrayList]@()
        Mock New-HuduPassword { $null = $script:pw.Add(@{ name = $Name; password = $Password; ptype = $PasswordableType }); [pscustomobject]@{ asset_password = [pscustomobject]@{ id = 50 + $script:pw.Count; name = $name } } }
        Mock New-HuduRelation { [pscustomobject]@{ relation = @{ id = 1 } } }
        Invoke-StagePasswords -Context $script:ctx -Result $script:result
        $script:result.Matched | Should -Be 1
        $script:result.Created | Should -Be 2
        ($script:pw | Where-Object name -eq 'Domain pw').password | Should -Be 's3cret'
        ($script:pw | Where-Object name -eq 'Domain pw').ptype | Should -BeNullOrEmpty
        ($script:pw | Where-Object name -eq 'Vaulted').password | Should -Be 'A256GCM.WAS-BLANK-REPLACE-WITH-REAL-PASSWORD'
        Should -Invoke New-HuduRelation -Times 1 -ParameterFilter { $FromableType -eq 'Website' -and $FromableID -eq 77 }
    }

    It 'Assets: matches by ITGlue ID, creates and populates new ones, queues relations, records a failed population' {
        Save-MigrationState -Name Companies -Value @([pscustomobject]@{ ITGID = '100'; HuduID = 10 })
        $a1 = New-TestITGItem -Id '1' -Name 'Known' -Extra @{ 'flexible-asset-type-id' = '30'; traits = [pscustomobject]@{} }
        $a2 = New-TestITGItem -Id '2' -Name 'Fresh' -Extra @{ 'flexible-asset-type-id' = '30'; traits = [pscustomobject]@{ notes = 'hello'; docs = [pscustomobject]@{ values = @([pscustomobject]@{ id = 444 }) } } }
        $a3 = New-TestITGItem -Id '3' -Name 'Breaks' -Extra @{ 'flexible-asset-type-id' = '30'; traits = [pscustomobject]@{ notes = 'x' } }
        Save-MigrationState -Name Layouts -Value @([pscustomobject]@{ ITGID = '30'; HuduID = 5; Name = 'Apps'; HuduObject = [pscustomobject]@{ id = 5; name = 'Apps' }; ITGAssets = @($a1, $a2, $a3) })
        Save-MigrationState -Name LayoutFields -Value @(
            [pscustomobject]@{ IGLayoutID = '30'; ITGParsedName = 'notes'; FieldName = 'Notes'; FieldType = 'Textbox'; HuduParsedName = 'notes'; Supported = $true; HuduLayoutField = @{ label = 'Notes'; field_type = 'RichText' } }
            [pscustomobject]@{ IGLayoutID = '30'; ITGParsedName = 'docs'; FieldName = 'Docs'; FieldType = 'Tag'; FieldSubType = 'Documents'; HuduParsedName = 'docs'; Supported = $false; HuduLayoutField = @{} }
        )
        $global:ITGPasswordsRaw = @()
        Mock Get-CoercedDate { '01/01/2024' }
        Mock Sync-HuduLayoutFields { [pscustomobject]@{ Added = @(); Failed = @(); TypeMismatches = @(); Error = $null } }
        Mock Sync-HuduListSelectValues { [pscustomobject]@{ Added = @(); Failed = @(); Normalized = @() } }
        Mock Get-HuduLayoutFieldKeys { $k = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase); foreach ($x in 'notes', 'itglue_id', 'itglue_url', 'itg_date_created', 'itg_date_last_updated', 'imported_from_itglue') { $null = $k.Add($x) }; , $k }
        Mock Get-HuduAssets { @(New-TestHuduAsset -Id 1 -Name 'Known' -Fields @{ 'ITGlue ID' = '1' }) }
        Mock New-HuduAsset { [pscustomobject]@{ asset = (New-TestHuduAsset -Id $(if ($Name -eq 'Fresh') { 2 } else { 3 }) -Name $Name) } }
        Mock Set-HuduAsset { if ($Id -eq 3) { $null } else { [pscustomobject]@{ asset = (New-TestHuduAsset -Id $Id -Name 'p' -Fields @{ Notes = 'hello' }) } } }
        Invoke-StageAssets -Context $script:ctx -Result $script:result
        $assets = Get-MigrationState -Name Assets
        ($assets | Where-Object ITGID -eq '1').MatchedBy | Should -Be 'ITGlueId'
        ($assets | Where-Object ITGID -eq '2').Imported | Should -Be 'Created-By-Script'
        ($assets | Where-Object ITGID -eq '3').Imported | Should -Be 'Update-Failed'
        $script:result.Created | Should -Be 1
        $script:result.Failed | Should -Be 1
        $rel = Get-MigrationState -Name RelationsToCreate
        @($rel).Count | Should -Be 1
        $rel[0].hudu_from_id | Should -Be 2
        $rel[0].relation_type | Should -Be 'Article'
        @(Get-MigrationState -Name FailedAssetWrites).Count | Should -Be 1
    }
}
