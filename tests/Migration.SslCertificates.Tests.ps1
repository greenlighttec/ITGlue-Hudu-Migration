BeforeAll {
    . (Join-Path $PSScriptRoot 'TestHelpers.ps1')
    $repo = Split-Path -Parent $PSScriptRoot
    . (Join-Path $repo 'Migration/Stages/SslCertificates.ps1')
    if (-not (Get-Command Set-HuduWebsite -ErrorAction SilentlyContinue)) {
        function global:Set-HuduWebsite { [CmdletBinding()] param($Id, $Name, [Alias('company_id')]$CompanyId, $Paused, $DisableDNS, $DisableSSL, $DisableWhois) }
    }
}

Describe 'SslCertificates stage' {
    BeforeEach {
        foreach ($e in $global:MigrationStateMap.Values) { Remove-Variable -Name $e.Variable -Scope Global -ErrorAction SilentlyContinue }
        $script:export = Join-Path $TestDrive ([guid]::NewGuid().Guid); $null = New-Item -ItemType Directory $script:export
        $script:ctx = New-MigrationContext -LogsPath (Join-Path $script:export 'logs') -Settings @{ ITGLueExportPath = $script:export; ImportSslCertificates = $true; SslCertificatesLayoutName = 'SSL Certificates' }
        $script:result = New-StageResult -Name T
        Save-MigrationState -Name Companies -Value @(
            [pscustomobject]@{ ITGID = '100'; HuduID = 10; CompanyName = 'Acme'; ITGCompanyObject = [pscustomobject]@{ attributes = [pscustomobject]@{ name = 'Acme' } } }
            [pscustomobject]@{ ITGID = '200'; HuduID = 20; CompanyName = 'Twin'; ITGCompanyObject = [pscustomobject]@{ attributes = [pscustomobject]@{ name = 'Twin' } } }
            [pscustomobject]@{ ITGID = '201'; HuduID = 21; CompanyName = 'Twin-1'; ITGCompanyObject = [pscustomobject]@{ attributes = [pscustomobject]@{ name = 'Twin' } } }
        )
        Save-MigrationState -Name Websites -Value @(
            [pscustomobject]@{ ITGID = 'w1'; HuduID = 71; Imported = 'Created-By-Script' }
            [pscustomobject]@{ ITGID = 'w2'; HuduID = 72; Imported = 'Pre-Existing' }
        )
        Mock Get-HuduAssetLayouts { @([pscustomobject]@{ id = 9; name = 'SSL Certificates' }) }
        Mock Get-HuduLayoutFieldKeys { $k = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase); foreach ($x in 'certificate', 'notes', 'enable_https_check') { $null = $k.Add($x) }; , $k }
        Mock Get-HuduWebsites { @(
            [pscustomobject]@{ id = 71; name = 'https://shop.acme.com'; company_id = 10; paused = $true; disable_ssl = $true; disable_dns = $true; disable_whois = $true }
            [pscustomobject]@{ id = 72; name = 'https://www.acme.com'; company_id = 10; paused = $true; disable_ssl = $true; disable_dns = $true; disable_whois = $true }
        ) }
        Mock Get-HuduAssets { @([pscustomobject]@{ id = 300; name = 'existing.acme.com'; company_id = 10 }) }
        Mock Set-HuduWebsite { [pscustomobject]@{ website = @{ id = $Id } } }
        $script:created = [System.Collections.ArrayList]@()
        Mock New-HuduAsset { $null = $script:created.Add(@{ Name = $Name; CompanyId = $CompanyId; Fields = $Fields }); [pscustomobject]@{ asset = [pscustomobject]@{ id = 400 + $script:created.Count; name = $Name } } }
    }

    It 'skips when the export has no SSL CSV' {
        Invoke-StageSslCertificates -Context $script:ctx -Result $script:result
        Should -Invoke New-HuduAsset -Times 0
        Should -Invoke Get-HuduAssetLayouts -Times 0
    }

    It 'covers by website, keeps existing, creates every other certificate in the company, skips ambiguous and unknown companies' {
        @(
            'id,organization,name,host,certificate,notes'
            '1,Acme,shop.acme.com,shop.acme.com,AAA,'
            '2,Acme,www.acme.com,www.acme.com,BBB,'
            '3,Acme,existing.acme.com,,CCC,'
            '4,Acme,vpn.acme.com,vpn.acme.com,DDD,vpn note'
            '5,Acme,mail.acme.com,,EEE,'
            '6,Twin,twin.com,twin.com,FFF,'
            '7,Nobody,x.com,x.com,GGG,'
        ) | Set-Content (Join-Path $script:export 'ssl_certificates.csv')
        Invoke-StageSslCertificates -Context $script:ctx -Result $script:result
        $s = Get-MigrationState -Name SslCertificates
        ($s | Where-Object ITGID -eq '1').Imported | Should -Be 'Covered-By-Website'
        ($s | Where-Object ITGID -eq '2').Imported | Should -Be 'Covered-By-Website'
        ($s | Where-Object ITGID -eq '3').Imported | Should -Be 'Pre-Existing'
        ($s | Where-Object ITGID -eq '4').Imported | Should -Be 'Created-By-Script'
        ($s | Where-Object ITGID -eq '5').Imported | Should -Be 'Created-By-Script'
        ($s | Where-Object ITGID -eq '6').Imported | Should -Be 'Skipped-Ambiguous-Company'
        ($s | Where-Object ITGID -eq '7').Imported | Should -Be 'Skipped-No-Company'
        # Only the website this migration created gets its checks turned on.
        Should -Invoke Set-HuduWebsite -Times 1 -Exactly -ParameterFilter { $Id -eq 71 -and $DisableSSL -eq 'false' }
        $script:created.Count | Should -Be 2
        $vpn = $script:created | Where-Object { $_.Name -eq 'vpn.acme.com' }
        $vpn.CompanyId | Should -Be 10
        ($vpn.Fields | Where-Object { $_.Contains('certificate') }).certificate | Should -Be 'DDD'
        ($vpn.Fields | Where-Object { $_.Contains('notes') }).notes | Should -Be 'vpn note'
        @($vpn.Fields | Where-Object { $_.Contains('enable https check') }).Count | Should -Be 1
        $mail = $script:created | Where-Object { $_.Name -eq 'mail.acme.com' }
        @($mail.Fields | Where-Object { $_.Contains('enable https check') }).Count | Should -Be 0
        $script:result.Created | Should -Be 2; $script:result.Matched | Should -Be 3; $script:result.Skipped | Should -Be 2
    }

    It 'a certificate with an empty host does not match every website' {
        @('id,organization,name,host,certificate,notes', '1,Acme,internal-ca,,AAA,') | Set-Content (Join-Path $script:export 'ssl_certificates.csv')
        Invoke-StageSslCertificates -Context $script:ctx -Result $script:result
        ((Get-MigrationState -Name SslCertificates) | Where-Object ITGID -eq '1').Imported | Should -Be 'Created-By-Script'
    }

    It 'fails clearly when the CSV is missing a required column' {
        @('id,organization,name', '1,Acme,a') | Set-Content (Join-Path $script:export 'ssl_certificates.csv')
        { Invoke-StageSslCertificates -Context $script:ctx -Result $script:result } | Should -Throw '*missing column(s): host, certificate*'
    }
}
