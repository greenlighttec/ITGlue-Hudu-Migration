BeforeAll {
    . (Join-Path $PSScriptRoot 'TestHelpers.ps1')
}

Describe 'Migration state' {
    BeforeEach {
        $script:logs = Join-Path $TestDrive ([guid]::NewGuid().Guid)
        $script:ctx = New-MigrationContext -LogsPath $script:logs
        foreach ($e in $global:MigrationStateMap.Values) { Remove-Variable -Name $e.Variable -Scope Global -ErrorAction SilentlyContinue }
    }

    It 'returns an empty list when neither memory nor file has the state' {
        $s = Get-MigrationState -Name Companies
        @($s).Count | Should -Be 0
        $s.GetType().Name | Should -Be 'ArrayList'
    }

    It 'throws naming the producing stage when required state is missing' {
        Register-MigrationStage -Number 10 -Name Companies -Function 'X' -Produces @('Companies')
        { Get-MigrationState -Name Companies -Required } | Should -Throw '*Run the Companies stage first*'
    }

    It 'saves to the legacy file name and session variable, and reads it back after the variable is cleared' {
        Save-MigrationState -Name Companies -Value @([pscustomobject]@{ ITGID = '1'; HuduID = 5 })
        Test-Path (Join-Path $script:logs 'Companies.json') | Should -BeTrue
        $global:MatchedCompanies.Count | Should -Be 1
        Remove-Variable -Name MatchedCompanies -Scope Global
        $back = Get-MigrationState -Name Companies
        $back[0].HuduID | Should -Be 5
    }

    It 'writes [] for an empty list' {
        Save-MigrationState -Name Websites -Value @()
        (Get-Content (Join-Path $script:logs 'Websites.json') -Raw).Trim() | Should -Be '[]'
    }

    It 'turns a single JSON object back into a list' {
        '{"ITGID":"7","HuduID":9}' | Set-Content (Join-Path $script:logs 'Contacts.json')
        $c = Get-MigrationState -Name Contacts
        @($c).Count | Should -Be 1
        $null = $c.Add([pscustomobject]@{ ITGID = '8' })
        $c.Count | Should -Be 2
    }

    It 'merges records by ITGID, replacing matches and keeping the rest' {
        $m = Merge-MigrationRecords -Existing @([pscustomobject]@{ ITGID = '1'; V = 'old' }, [pscustomobject]@{ ITGID = '2'; V = 'keep' }) -Updates @([pscustomobject]@{ ITGID = '1'; V = 'new' }, [pscustomobject]@{ ITGID = '3'; V = 'add' })
        $m.Count | Should -Be 3
        ($m | Where-Object ITGID -eq '1').V | Should -Be 'new'
        ($m | Where-Object ITGID -eq '2').V | Should -Be 'keep'
    }
}

Describe 'Filters' {
    It 'filters by IT Glue item id and company id' {
        $ctx = New-MigrationContext -LogsPath (Join-Path $TestDrive 'f') -ITGIds @('2') -CompanyITGIds @('100')
        $items = @((New-TestITGItem -Id '1' -Name a), (New-TestITGItem -Id '2' -Name b), (New-TestITGItem -Id '2' -Name c -OrgId '200'))
        $r = Select-MigrationItems -Context $ctx -Items $items
        @($r).Count | Should -Be 1
        $r[0].attributes.name | Should -Be 'b'
    }

    It 'applies company scope from settings' {
        $ctx = New-MigrationContext -LogsPath (Join-Path $TestDrive 'g') -Settings @{ ScopedMigration = $true; ScopedCompanyITGIds = @('200') }
        $items = @((New-TestITGItem -Id '1' -Name a), (New-TestITGItem -Id '2' -Name b -OrgId '200'))
        $r = Select-InMigrationScope -Context $ctx -Items $items
        @($r).Count | Should -Be 1
        $r[0].attributes.name | Should -Be 'b'
    }
}

Describe 'Stage runner' {
    BeforeEach {
        $global:MigrationStageRegistry = [System.Collections.ArrayList]@()
        $script:logs = Join-Path $TestDrive ([guid]::NewGuid().Guid)
        $script:ctx = New-MigrationContext -LogsPath $script:logs -Settings @{ ImportThing = $true }
        Remove-Variable -Name ManualActions -Scope Global -ErrorAction SilentlyContinue
        Mock Send-MigrationStatus { }
        function global:Invoke-StageOk { param($Context, $Result) Add-StageCount $Result Created 2 }
        function global:Invoke-StageErrors { param($Context, $Result) Add-StageCount $Result Failed; Add-MigrationManualAction -Type T -Name n -Result $Result }
        function global:Invoke-StageBoom { param($Context, $Result) throw 'kaput' }
    }

    It 'marks completed, completed_with_errors and failed' {
        Register-MigrationStage -Number 1 -Name Ok -Function Invoke-StageOk
        Register-MigrationStage -Number 2 -Name Errors -Function Invoke-StageErrors
        Register-MigrationStage -Number 3 -Name Boom -Function Invoke-StageBoom
        (Invoke-MigrationStage -Name Ok).Status | Should -Be 'completed'
        $e = Invoke-MigrationStage -Name Errors
        $e.Status | Should -Be 'completed_with_errors'
        $e.ManualActions | Should -Be 1
        $b = Invoke-MigrationStage -Name Boom
        $b.Status | Should -Be 'failed'
        $b.Error | Should -Be 'kaput'
        (Get-Content (Join-Path $script:logs 'ManualActions.json') -Raw | ConvertFrom-Json).Count | Should -Be 1
    }

    It 'sends phase_started and phase_completed for each stage' {
        Register-MigrationStage -Number 1 -Name Ok -Function Invoke-StageOk
        $null = Invoke-MigrationStage -Name Ok -PhaseNumber 1 -PhaseTotal 1
        Should -Invoke Send-MigrationStatus -Times 1 -ParameterFilter { $EventName -eq 'phase_started' -and $PhaseName -eq 'Ok' }
        Should -Invoke Send-MigrationStatus -Times 1 -ParameterFilter { $EventName -eq 'phase_completed' -and $Result.Status -eq 'completed' }
    }

    It 'stops after a failed stage, but continues past a ContinueOnFailure stage' {
        Register-MigrationStage -Number 1 -Name WrapBoom -Function Invoke-StageBoom -ContinueOnFailure
        Register-MigrationStage -Number 2 -Name Ok -Function Invoke-StageOk
        Register-MigrationStage -Number 3 -Name Boom -Function Invoke-StageBoom
        Register-MigrationStage -Number 4 -Name Never -Function Invoke-StageOk
        $status = Invoke-Migration
        $status | Should -Be 'failed'
        $script:ctx.Results.Name | Should -Be @('WrapBoom', 'Ok', 'Boom')
    }

    It 'skips disabled stages and, on resume, stages completed earlier' {
        Register-MigrationStage -Number 1 -Name Ok -Function Invoke-StageOk
        Register-MigrationStage -Number 2 -Name Disabled -Function Invoke-StageOk -EnabledSetting ImportOther
        $null = Invoke-Migration
        $script:ctx.Results.Name | Should -Be @('Ok')
        $script:ctx = New-MigrationContext -LogsPath $script:logs -Settings @{ ImportThing = $true }
        $null = Invoke-Migration
        $script:ctx.Results[0].Status | Should -Be 'skipped'
    }

    It 'runs explicitly requested stages even when completed before' {
        Register-MigrationStage -Number 1 -Name Ok -Function Invoke-StageOk
        $null = Invoke-Migration
        $script:ctx = New-MigrationContext -LogsPath $script:logs
        $null = Invoke-Migration -Stages Ok
        $script:ctx.Results[0].Status | Should -Be 'completed'
    }

    It 'treats a stage as completed when its legacy log exists and there is no manifest entry' {
        Register-MigrationStage -Number 1 -Name Companies -Function Invoke-StageOk -Produces @('Companies')
        '[]' | Set-Content (Join-Path $script:logs 'Companies.json')
        $null = Invoke-Migration
        $script:ctx.Results[0].Status | Should -Be 'skipped'
    }

    It 'runs a stage whose log was written by an earlier stage once the manifest has entries' {
        # ArticleStubs writes Articles.json, which ArticleContent produces; ArticleContent must still run.
        Register-MigrationStage -Number 1 -Name Stubs -Function Invoke-StageOk -Produces @('ArticleBase')
        Register-MigrationStage -Number 2 -Name Content -Function Invoke-StageOk -Produces @('Articles')
        $null = Invoke-Migration -Stages Stubs
        '[]' | Set-Content (Join-Path $script:logs 'Articles.json')
        $null = Invoke-Migration
        ($script:ctx.Results | Where-Object Name -eq 'Content').Status | Should -Be 'completed'
    }

    It 'rejects Incremental mode for now' {
        Register-MigrationStage -Number 1 -Name Ok -Function Invoke-StageOk
        { Invoke-MigrationStage -Name Ok -Mode Incremental } | Should -Throw '*not implemented*'
    }
}

Describe 'Company lookup' {
    It 'keys every company by its own IT Glue id (more than one company)' {
        $null = New-MigrationContext -LogsPath (Join-Path $TestDrive 'lk')
        Save-MigrationState -Name Companies -Value @([pscustomobject]@{ ITGID = '100'; HuduID = 10 }, [pscustomobject]@{ ITGID = '200'; HuduID = 20 })
        $map = Get-ITGCompanyLookup
        $map.Keys.Count | Should -Be 2
        $map['200'].HuduID | Should -Be 20
    }
    It 'scope ids come back one per company' {
        $ctx = New-MigrationContext -LogsPath (Join-Path $TestDrive 'lk2') -Settings @{ ScopedMigration = $true }
        Remove-Variable -Name ScopedCompanyIds -Scope Global -ErrorAction SilentlyContinue
        Save-MigrationState -Name Companies -Value @([pscustomobject]@{ ITGID = '100' }, [pscustomobject]@{ ITGID = '200' })
        (Get-MigrationScopeIds -Context $ctx) | Should -Be @('100', '200')
    }
}

Describe 'Menu run options' {
    BeforeAll { . (Join-Path (Split-Path -Parent $PSScriptRoot) 'Migration/Migration.Menu.ps1') }
    It 'resets mode and filters between runs' {
        $ctx = New-MigrationContext -LogsPath (Join-Path $TestDrive 'menu')
        Set-MigrationRunOptions -Mode Repair -ITGIds @('5') -CompanyITGIds @('100')
        $ctx.Mode | Should -Be 'Repair'
        $ctx.Filter.CompanyITGIds | Should -Be @('100')
        Set-MigrationRunOptions -Mode Full
        $ctx.Mode | Should -Be 'Full'
        $ctx.Filter.ITGIds.Count | Should -Be 0
        $ctx.Filter.CompanyITGIds.Count | Should -Be 0
    }
    It 'counts failed items per stage from the saved state' {
        $null = New-MigrationContext -LogsPath (Join-Path $TestDrive 'menu2')
        Remove-Variable -Name MatchedAssets -Scope Global -ErrorAction SilentlyContinue
        Save-MigrationState -Name Assets -Value @([pscustomobject]@{ ITGID = '1'; Imported = 'Update-Failed' }, [pscustomobject]@{ ITGID = '2'; Imported = 'Created-By-Script' }, [pscustomobject]@{ ITGID = '3'; Imported = 'Create-Failed' })
        Get-StageFailureCount -Stage ([pscustomobject]@{ Produces = @('Assets', 'AssetPasswords') }) | Should -Be 2
    }
}

Describe 'Menu flow' {
    BeforeAll { . (Join-Path (Split-Path -Parent $PSScriptRoot) 'Migration/Migration.Menu.ps1') }
    BeforeEach {
        $global:MigrationStageRegistry = [System.Collections.ArrayList]@()
        foreach ($e in $global:MigrationStateMap.Values) { Remove-Variable -Name $e.Variable -Scope Global -ErrorAction SilentlyContinue }
        $script:ctx = New-MigrationContext -LogsPath (Join-Path $TestDrive ([guid]::NewGuid().Guid))
        Save-MigrationState -Name Companies -Value @([pscustomobject]@{ ITGID = '100'; CompanyName = 'Acme Corp' }, [pscustomobject]@{ ITGID = '200'; CompanyName = 'Beta' })
        Register-MigrationStage -Number 10 -Name Companies -Function 'Invoke-StageNoop' -Produces @('Companies')
        Register-MigrationStage -Number 20 -Name Contacts -Function 'Invoke-StageNoop' -Produces @('Contacts')
        Mock Send-MigrationStatus { }
        $script:runs = [System.Collections.ArrayList]@()
        Mock Invoke-Migration { $null = $script:runs.Add([pscustomobject]@{ Stages = $Stages; Mode = $script:ctx.Mode; Companies = @($script:ctx.Filter.CompanyITGIds) }); 'completed' }
    }

    It 'runs chosen stages for a company picked by name, then exits' {
        $script:answers = [System.Collections.Queue]::new([object[]]@('2', '2', 'n', 'y', 'acme', '', '0'))
        Mock Read-Host { $script:answers.Dequeue() }
        $script:after = 0
        Show-MigrationMenu -BeforeRun { $true } -AfterRun { param($s) $script:after++ } -OnSettingsChanged { }
        $script:runs.Count | Should -Be 1
        $script:runs[0].Stages | Should -Be @('Contacts')
        $script:runs[0].Mode | Should -Be 'Full'
        $script:runs[0].Companies | Should -Be @('100')
        $script:after | Should -Be 1
    }

    It 'start/continue runs everything in Full mode without a filter' {
        $script:answers = [System.Collections.Queue]::new([object[]]@('1', '0'))
        Mock Read-Host { $script:answers.Dequeue() }
        $script:ctx.Filter.CompanyITGIds = @('999')
        Show-MigrationMenu -BeforeRun { $true } -AfterRun { param($s) } -OnSettingsChanged { }
        $script:runs[0].Stages | Should -BeNullOrEmpty
        $script:runs[0].Companies.Count | Should -Be 0
    }

    It 'does not run when pre-flight says no, and survives an error' {
        $script:answers = [System.Collections.Queue]::new([object[]]@('1', '4', '0'))
        Mock Read-Host { $script:answers.Dequeue() }
        Show-MigrationMenu -BeforeRun { $false } -AfterRun { param($s) } -OnSettingsChanged { throw 'Setup cancelled; nothing was saved.' }
        $script:runs.Count | Should -Be 0
    }
}
