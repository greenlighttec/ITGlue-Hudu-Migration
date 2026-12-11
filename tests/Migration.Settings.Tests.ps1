BeforeAll {
    . (Join-Path $PSScriptRoot 'TestHelpers.ps1')
}

Describe 'Settings resolution' {
    BeforeEach {
        foreach ($v in @('environmentSettings') + @(Get-MigrationSettingsSchema | ForEach-Object { $_.Variables })) { Remove-Variable -Name $v -Scope Global -ErrorAction SilentlyContinue }
        $script:path = Join-Path $TestDrive "settings-$([guid]::NewGuid().Guid).json"
        $script:export = Join-Path $TestDrive 'export'; $null = New-Item -ItemType Directory -Path $script:export -Force
        'id,name' | Set-Content (Join-Path $script:export 'organizations.csv')
        $script:base = @{
            HuduBaseDomain = 'https://hudu.example'; ITGURL = 'https://acme.itglue.com'; ITGAPIEndpoint = 'https://api.itglue.com'
            HuduAPIKey = (ConvertTo-StoredSecret ('h' * 24)); ITGKey = (ConvertTo-StoredSecret ('i' * 102))
            ITGLueExportPath = $script:export; InternalCompany = 'Acme'; ImportPasswords = $false
        }
        Save-MigrationSettingsFile -Settings $script:base -Path $script:path
    }

    It 'loads the file, applies defaults and the default log folder' {
        $s = Resolve-MigrationSettings -Path $script:path -NonInteractive
        $s.ImportCompanies | Should -BeTrue
        $s.ImportPasswords | Should -BeFalse
        $s.LayoutCollisionPolicy | Should -Be 'Stop'
        $s.MigrationLogs | Should -Match 'acme\.itglue\.com'
    }

    It 'uses only the settings file: a variable left in the session does not change it' {
        $global:ImportPasswords = $true
        (Resolve-MigrationSettings -Path $script:path -NonInteractive).ImportPasswords | Should -BeFalse
    }

    It 'picks up edits to the file on the next load in the same session' {
        $s = Resolve-MigrationSettings -Path $script:path -NonInteractive
        Publish-MigrationSettings -Settings $s
        $file = Read-MigrationSettingsFile -Path $script:path; $file.ImportPasswords = $true; Save-MigrationSettingsFile -Settings $file -Path $script:path
        (Resolve-MigrationSettings -Path $script:path -NonInteractive).ImportPasswords | Should -BeTrue
    }

    It 'never writes internal keys into the settings file' {
        $s = Resolve-MigrationSettings -Path $script:path -NonInteractive
        Save-MigrationSettingsFile -Settings $s -Path $script:path
        (Read-MigrationSettingsFile -Path $script:path).ContainsKey('__SettingsPath') | Should -BeFalse
    }

    It 'fails unattended when a required setting is missing' {
        $file = Read-MigrationSettingsFile -Path $script:path; $file.Remove('InternalCompany'); Save-MigrationSettingsFile -Settings $file -Path $script:path
        { Resolve-MigrationSettings -Path $script:path -NonInteractive } | Should -Throw '*InternalCompany*'
    }

    It 'publishes the legacy session variables and decrypts keys' {
        $s = Resolve-MigrationSettings -Path $script:path -NonInteractive
        Publish-MigrationSettings -Settings $s
        $global:HuduAPIKey | Should -Be ('h' * 24)
        $global:ITGBaseURI | Should -Be 'https://api.itglue.com'
        $global:settings.MigrationLogs | Should -Be $s.MigrationLogs
        $global:LocImportAssetLayoutName | Should -Be 'Locations'
        $global:settings.HuduAPIKey | Should -Not -Be ('h' * 24)
    }

    It 'publishes custom layout names, and the defaults when they are blank' {
        $file = Read-MigrationSettingsFile -Path $script:path
        $file.ConImportAssetLayoutName = 'Infinit Contacts'; $file.LocImportAssetLayoutName = ' '
        Save-MigrationSettingsFile -Settings $file -Path $script:path
        Publish-MigrationSettings -Settings (Resolve-MigrationSettings -Path $script:path -NonInteractive)
        $global:ConImportAssetLayoutName | Should -Be 'Infinit Contacts'
        $global:LocImportAssetLayoutName | Should -Be 'Locations'
        $global:ConfigMigrationName | Should -Be 'Configurations'
    }
}

Describe 'Export check' {
    It 'blocks when passwords.csv is missing and passwords or assets are migrated' {
        $export = Join-Path $TestDrive 'exp2'; $null = New-Item -ItemType Directory -Path $export -Force
        'id,name' | Set-Content (Join-Path $export 'organizations.csv')
        $r = Test-MigrationExport -Settings @{ ITGLueExportPath = $export; ImportPasswords = $true }
        ($r.Problems -join ' ') | Should -Match 'passwords.csv'
        $r2 = Test-MigrationExport -Settings @{ ITGLueExportPath = $export; ImportPasswords = $false; ImportFlexibleAssets = $false }
        $r2.Problems.Count | Should -Be 0
    }

    It 'detects vaulted passwords' {
        $export = Join-Path $TestDrive 'exp3'; $null = New-Item -ItemType Directory -Path $export -Force
        'id,name' | Set-Content (Join-Path $export 'organizations.csv')
        "id,organization,password`n1,Org,`n2,Org,AES256GCM:xx`n3,Org,plain" | Set-Content (Join-Path $export 'passwords.csv')
        $r = Test-MigrationExport -Settings @{ ITGLueExportPath = $export; ImportPasswords = $true }
        @($global:VaultedPasswords).Count | Should -Be 2
        $global:shouldRunVaultJob | Should -BeFalse
        ($r.Warnings -join ' ') | Should -Match 'vaulted'
    }
}
