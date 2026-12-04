BeforeAll {
    . (Join-Path $PSScriptRoot 'TestHelpers.ps1')
}

Describe 'Matching' {
    BeforeAll {
        $script:assets = @(
            (New-TestHuduAsset -Id 1 -Name 'Server A' -Fields @{ 'ITGlue ID' = '500' })
            (New-TestHuduAsset -Id 2 -Name 'Server B' -Fields @{ 'ITGlue URL' = 'https://itg.example/100/configurations/600' })
            (New-TestHuduAsset -Id 3 -Name 'Lonely' )
            (New-TestHuduAsset -Id 4 -Name 'Twin')
            (New-TestHuduAsset -Id 5 -Name 'twin')
            (New-TestHuduAsset -Id 6 -Name 'Owned' -Fields @{ 'ITGlue ID' = '999' })
        )
        $script:index = New-HuduAssetIndex -Assets $script:assets
    }

    It 'parses the IT Glue id from the end of a URL' {
        Get-ITGIdFromUrl 'https://x.itglue.com/2539273/assets/76032-applications/records/2608837' | Should -Be '2608837'
        Get-ITGIdFromUrl 'https://x.itglue.com/1/configurations/42/?tab=1' | Should -Be '42'
        Get-ITGIdFromUrl '' | Should -BeNullOrEmpty
    }

    It 'matches by previous Hudu id first' {
        (Find-HuduAssetMatch -Index $script:index -ITGId '500' -PreviousHuduId 3).MatchedBy | Should -Be 'Previous'
    }
    It 'matches by ITGlue ID field' {
        $m = Find-HuduAssetMatch -Index $script:index -ITGId '500' -Name 'whatever' -CompanyId 10
        $m.MatchedBy | Should -Be 'ITGlueId'; $m.Asset.id | Should -Be 1
    }
    It 'matches by the id in ITGlue URL' {
        $m = Find-HuduAssetMatch -Index $script:index -ITGId '600' -Name 'x' -CompanyId 10
        $m.MatchedBy | Should -Be 'ITGlueUrl'; $m.Asset.id | Should -Be 2
    }
    It 'matches a single unclaimed name in the company' {
        $m = Find-HuduAssetMatch -Index $script:index -ITGId '700' -Name 'Lonely' -CompanyId 10
        $m.MatchedBy | Should -Be 'Name'; $m.Asset.id | Should -Be 3
    }
    It 'does not match a name in another company' {
        (Find-HuduAssetMatch -Index $script:index -ITGId '700' -Name 'Lonely' -CompanyId 11).MatchedBy | Should -Be 'None'
    }
    It 'reports two or more name matches as ambiguous' {
        $m = Find-HuduAssetMatch -Index $script:index -ITGId '701' -Name 'TWIN' -CompanyId 10
        $m.MatchedBy | Should -Be 'Ambiguous'; @($m.Candidates).Count | Should -Be 2
    }
    It 'never name-matches an asset that already belongs to another IT Glue item' {
        (Find-HuduAssetMatch -Index $script:index -ITGId '702' -Name 'Owned' -CompanyId 10).MatchedBy | Should -Be 'None'
    }
    It 'skips assets claimed earlier in the run' {
        $claimed = [System.Collections.Generic.HashSet[string]]::new(); $null = $claimed.Add('3')
        (Find-HuduAssetMatch -Index $script:index -ITGId '703' -Name 'Lonely' -CompanyId 10 -Claimed $claimed).MatchedBy | Should -Be 'None'
    }
}

Describe 'Sync-MigrationAssetItems' {
    BeforeEach {
        foreach ($e in $global:MigrationStateMap.Values) { Remove-Variable -Name $e.Variable -Scope Global -ErrorAction SilentlyContinue }
        $script:ctx = New-MigrationContext -LogsPath (Join-Path $TestDrive ([guid]::NewGuid().Guid)) -Settings @{ LayoutCollisionPolicy = 'Merge' }
        Save-MigrationState -Name Companies -Value @([pscustomobject]@{ ITGID = '100'; HuduID = 10; CompanyName = 'Org' })
        $script:result = New-StageResult -Name T
        $script:layout = [pscustomobject]@{ id = 5; name = 'Things'; fields = @(
            [pscustomobject]@{ label = 'Notes'; field_type = 'RichText' }, [pscustomobject]@{ label = 'ITGlue ID'; field_type = 'Text' },
            [pscustomobject]@{ label = 'ITGlue URL'; field_type = 'Text' }, [pscustomobject]@{ label = 'ITG Date Created'; field_type = 'Date' },
            [pscustomobject]@{ label = 'ITG Date Last Updated'; field_type = 'Date' }) }
        $script:HuduLayoutFieldKeyCache = @{}
        Mock Get-HuduAssetLayouts { $script:layout }
        Mock Sync-HuduLayoutFields { [pscustomobject]@{ Added = @(); Failed = @(); TypeMismatches = @(); Error = $null } }
        Mock Sync-HuduListSelectValues { [pscustomobject]@{ Added = @(); Failed = @(); Normalized = @() } }
        Mock Get-CoercedDate { '01/01/2024' }
        $script:existing = @((New-TestHuduAsset -Id 1 -Name 'Known' -Fields @{ 'ITGlue ID' = '1' }), (New-TestHuduAsset -Id 2 -Name 'ByName'), (New-TestHuduAsset -Id 3 -Name 'Dup'), (New-TestHuduAsset -Id 4 -Name 'Dup'))
        Mock Get-HuduAssets { $script:existing }
        $script:created = [System.Collections.ArrayList]@()
        Mock New-HuduAsset { $null = $script:created.Add(@{ Name = $Name; Fields = $Fields }); [pscustomobject]@{ asset = (New-TestHuduAsset -Id (100 + $script:created.Count) -Name $Name) } }
        $script:updated = [System.Collections.ArrayList]@()
        Mock Set-HuduAsset { $null = $script:updated.Add(@{ Id = $Id; Fields = $Fields }); [pscustomobject]@{ asset = (New-TestHuduAsset -Id $Id -Name 'u') } }
        $script:map = { [ordered]@{ 'Notes' = "note for $($args[0].attributes.name)"; 'NotOnLayout' = 'x' } }
    }

    It 'matches by ID, backfills a name match, flags duplicates and creates the rest' {
        $items = @((New-TestITGItem -Id '1' -Name 'Known'), (New-TestITGItem -Id '2' -Name 'ByName'), (New-TestITGItem -Id '3' -Name 'Dup'), (New-TestITGItem -Id '4' -Name 'New one'), (New-TestITGItem -Id '5' -Name 'Orphan' -OrgId '999'))
        $records = Sync-MigrationAssetItems -Context $script:ctx -Result $script:result -MigrationName Things -LayoutName Things -FieldMap $script:map -ITGItems $items
        @($records).Count | Should -Be 5
        ($records | Where-Object ITGID -eq '1').MatchedBy | Should -Be 'ITGlueId'
        ($records | Where-Object ITGID -eq '2').MatchedBy | Should -Be 'Name'
        ($records | Where-Object ITGID -eq '3').Imported | Should -Be 'Ambiguous'
        ($records | Where-Object ITGID -eq '4').Imported | Should -Be 'Created-By-Script'
        ($records | Where-Object ITGID -eq '5').Imported | Should -Be 'Skipped-No-Company'
        $script:result.Created | Should -Be 1
        $script:result.Updated | Should -Be 1
        $script:result.Matched | Should -Be 1
        $script:result.Skipped | Should -Be 2
        # Backfill wrote the IT Glue ID onto the name-matched asset.
        $u = $script:updated | Where-Object Id -eq 2
        @($u.Fields | Where-Object { $_.ContainsKey('ITGlue ID') }).Count | Should -Be 1
        # Fields not on the layout are dropped from the create payload.
        @($script:created[0].Fields | Where-Object { $_.ContainsKey('NotOnLayout') }).Count | Should -Be 0
        @($script:created[0].Fields | Where-Object { $_.ContainsKey('Notes') }).Count | Should -Be 1
        @($global:ManualActions | Where-Object Type -like '*ambiguous*').Count | Should -Be 1
    }

    It 'in Repair mode only processes failed or missing records' {
        $script:ctx.Mode = 'Repair'
        $prev = @(
            [pscustomobject]@{ ITGID = '1'; HuduID = 1; Imported = 'Created-By-Script'; HuduObject = $script:existing[0] }
            [pscustomobject]@{ ITGID = '4'; HuduID = ''; Imported = 'Create-Failed' }
        )
        $items = @((New-TestITGItem -Id '1' -Name 'Known'), (New-TestITGItem -Id '4' -Name 'New one'))
        $records = Sync-MigrationAssetItems -Context $script:ctx -Result $script:result -MigrationName Things -LayoutName Things -FieldMap $script:map -ITGItems $items -PreviousRecords $prev
        @($records).Count | Should -Be 1
        $records[0].ITGID | Should -Be '4'
        $records[0].Imported | Should -Be 'Created-By-Script'
    }

    It 'stops on an existing layout this migration has not used when the policy is Stop' {
        $script:ctx.Settings['LayoutCollisionPolicy'] = 'Stop'
        { Sync-MigrationAssetItems -Context $script:ctx -Result $script:result -MigrationName Things -LayoutName Things -FieldMap $script:map -ITGItems @((New-TestITGItem -Id '9' -Name 'x')) } | Should -Throw '*already exists*'
    }

    It 'records a failed create without stopping' {
        Mock New-HuduAsset { $null }
        $records = Sync-MigrationAssetItems -Context $script:ctx -Result $script:result -MigrationName Things -LayoutName Things -FieldMap $script:map -ITGItems @((New-TestITGItem -Id '9' -Name 'x'))
        $records[0].Imported | Should -Be 'Create-Failed'
        $script:result.Failed | Should -Be 1
    }
}
