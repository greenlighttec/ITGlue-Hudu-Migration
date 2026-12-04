BeforeAll {
    . (Join-Path $PSScriptRoot 'TestHelpers.ps1')
}

Describe 'Webhook signature' {
    It 'matches an independently computed HMAC-SHA256 over "<timestamp>.<body>"' {
        $sig = Get-MigrationWebhookSignature -Secret 'test-secret-1234567' -Timestamp '1700000000' -Body '{"a":1}'
        # Reference value computed with: printf '1700000000.{"a":1}' | openssl dgst -sha256 -hmac 'test-secret-1234567'
        $sig | Should -Be 'sha256=55d6fc097686006a165e46ac6b5a8beb9b21ed2edc4ad9cdd04615b30393f2b8'
    }
}

Describe 'Send-MigrationStatus' {
    BeforeEach {
        $script:secret = 'a-long-webhook-secret'
        $script:ctx = New-MigrationContext -LogsPath (Join-Path $TestDrive 'w') -Settings @{
            ITGURL = 'https://acme.itglue.com'; WebhookUrl = 'https://hooks.example/migration'; WebhookSecret = (ConvertTo-StoredSecret $script:secret)
        }
        $script:sent = $null
        Mock Invoke-WebRequest { $script:sent = @{ Uri = $Uri; Headers = $Headers; Body = [System.Text.Encoding]::UTF8.GetString($Body) } }
    }

    It 'posts a signed phase_completed payload with counts and no secrets' {
        $r = New-StageResult -Name Assets; $r.Created = 3; $r.Failed = 1; $r.Status = 'completed_with_errors'; $r.FinishedAt = $r.StartedAt.AddSeconds(30)
        Send-MigrationStatus -Event phase_completed -Context $script:ctx -PhaseName Assets -PhaseNumber 7 -PhaseTotal 21 -Result $r
        $script:sent | Should -Not -BeNullOrEmpty
        $body = $script:sent.Body | ConvertFrom-Json
        $body.event | Should -Be 'phase_completed'
        $body.phase | Should -Be 'Assets'
        $body.phase_number | Should -Be 7
        $body.status | Should -Be 'completed_with_errors'
        $body.counts.created | Should -Be 3
        $body.counts.failed | Should -Be 1
        $body.migration | Should -Be 'acme.itglue.com'
        $script:sent.Body | Should -Not -Match $script:secret
        $expected = Get-MigrationWebhookSignature -Secret $script:secret -Timestamp $script:sent.Headers['X-Migration-Timestamp'] -Body $script:sent.Body
        $script:sent.Headers['X-Migration-Signature'] | Should -Be $expected
        $script:sent.Headers['X-Migration-Event'] | Should -Be 'phase_completed'
    }

    It 'does nothing when no URL is configured' {
        $script:ctx.Settings['WebhookUrl'] = $null
        Send-MigrationStatus -Event run_started -Context $script:ctx
        Should -Invoke Invoke-WebRequest -Times 0
    }

    It 'refuses http:// URLs and unsigned delivery' {
        $script:ctx.Settings['WebhookUrl'] = 'http://hooks.example/x'
        Send-MigrationStatus -Event run_started -Context $script:ctx -WarningAction SilentlyContinue
        $script:ctx.Settings['WebhookUrl'] = 'https://hooks.example/x'; $script:ctx.Settings['WebhookSecret'] = $null
        Send-MigrationStatus -Event run_started -Context $script:ctx -WarningAction SilentlyContinue
        Should -Invoke Invoke-WebRequest -Times 0
    }

    It 'never throws when delivery fails' {
        Mock Invoke-WebRequest { throw 'network down' }
        Mock Start-Sleep { }
        { Send-MigrationStatus -Event run_started -Context $script:ctx -WarningAction SilentlyContinue } | Should -Not -Throw
        Should -Invoke Invoke-WebRequest -Times 3
    }

    It 'run_completed sums the stage counts and lists phases' {
        $a = New-StageResult -Name A; $a.Created = 2; $a.Status = 'completed'
        $b = New-StageResult -Name B; $b.Failed = 1; $b.Status = 'completed_with_errors'
        $null = $script:ctx.Results.Add($a); $null = $script:ctx.Results.Add($b)
        Send-MigrationStatus -Event run_completed -Context $script:ctx -PhaseTotal 2 -RunStatus completed_with_errors
        $body = $script:sent.Body | ConvertFrom-Json
        $body.status | Should -Be 'completed_with_errors'
        $body.counts.created | Should -Be 2
        $body.counts.failed | Should -Be 1
        $body.phases.Count | Should -Be 2
    }
}
