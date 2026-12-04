# Signed status webhooks. See docs/ARCHITECTURE.md "Status webhook".
# Body: JSON with run/phase/status/counts. Headers: X-Migration-Event, X-Migration-Timestamp,
# X-Migration-Signature = "sha256=" + hex HMAC-SHA256(secret, "<timestamp>.<body>").
# Delivery problems are reported and never stop the migration. Secrets and item contents are never sent or logged.

function Get-MigrationWebhookSignature {
    param(
        [Parameter(Mandatory)][string]$Secret,
        [Parameter(Mandatory)][string]$Timestamp,
        [Parameter(Mandatory)][string]$Body
    )
    $hmac = [System.Security.Cryptography.HMACSHA256]::new([System.Text.Encoding]::UTF8.GetBytes($Secret))
    try {
        $hash = $hmac.ComputeHash([System.Text.Encoding]::UTF8.GetBytes("$Timestamp.$Body"))
        return 'sha256=' + ([System.Convert]::ToHexString($hash).ToLowerInvariant())
    } finally { $hmac.Dispose() }
}

function Test-MigrationWebhookUrl {
    param([string]$Url)
    if ([string]::IsNullOrWhiteSpace($Url)) { return $false }
    $uri = $null
    if (-not [System.Uri]::TryCreate($Url, [System.UriKind]::Absolute, [ref]$uri)) { return $false }
    return ($uri.Scheme -eq 'https')
}

function New-MigrationWebhookPayload {
    param(
        [Parameter(Mandatory)][Alias('Event')][string]$EventName,
        [Parameter(Mandatory)]$Context,
        [string]$PhaseName,
        [int]$PhaseNumber = 0,
        [int]$PhaseTotal = 0,
        $Result,
        [string]$RunStatus
    )
    $payload = [ordered]@{
        event        = $EventName
        run_id       = $Context.RunId
        migration    = "$($Context.Settings['ITGURL'])" -replace '^https?://', ''
        mode         = $Context.Mode
        filtered     = (Test-MigrationFilterActive -Context $Context)
        phase_number = $PhaseNumber
        phase_total  = $PhaseTotal
        phase        = $PhaseName
        status       = $null
        started_at   = $null
        finished_at  = $null
        duration_seconds = $null
        counts       = $null
        manual_actions_added = $null
        error        = $null
        sent_at      = (Get-Date).ToUniversalTime().ToString('o')
    }
    if ($Result) {
        $payload.status = $Result.Status
        $payload.started_at = $Result.StartedAt.ToString('o')
        if ($Result.FinishedAt) {
            $payload.finished_at = $Result.FinishedAt.ToString('o')
            $payload.duration_seconds = [math]::Round(($Result.FinishedAt - $Result.StartedAt).TotalSeconds, 1)
        }
        $payload.counts = [ordered]@{ created = $Result.Created; updated = $Result.Updated; matched = $Result.Matched; skipped = $Result.Skipped; failed = $Result.Failed }
        $payload.manual_actions_added = $Result.ManualActions
        if ($Result.Error) { $payload.error = "$($Result.Error)".Substring(0, [math]::Min(500, "$($Result.Error)".Length)) }
    }
    if ($EventName -eq 'run_started') {
        $payload.status = 'running'
        $payload.started_at = $Context.StartedAt.ToString('o')
    }
    if ($EventName -eq 'run_completed') {
        $payload.status = $RunStatus
        $payload.started_at = $Context.StartedAt.ToString('o')
        $payload.finished_at = (Get-Date).ToUniversalTime().ToString('o')
        $payload.duration_seconds = [math]::Round(((Get-Date).ToUniversalTime() - $Context.StartedAt).TotalSeconds, 1)
        $phases = @($Context.Results)
        $payload.counts = [ordered]@{
            created = ($phases | Measure-Object Created -Sum).Sum ?? 0
            updated = ($phases | Measure-Object Updated -Sum).Sum ?? 0
            matched = ($phases | Measure-Object Matched -Sum).Sum ?? 0
            skipped = ($phases | Measure-Object Skipped -Sum).Sum ?? 0
            failed  = ($phases | Measure-Object Failed -Sum).Sum ?? 0
        }
        $payload.phases = @($phases | ForEach-Object { [ordered]@{ phase = $_.Name; status = $_.Status; failed = $_.Failed } })
    }
    return $payload
}

function Get-MigrationWebhookSecret {
    param([Parameter(Mandatory)]$Context)
    $stored = $Context.Settings['WebhookSecret']
    if ([string]::IsNullOrWhiteSpace("$stored")) { return $null }
    try {
        $secure = $stored | ConvertTo-SecureString -ErrorAction Stop
        return [System.Net.NetworkCredential]::new('', $secure).Password
    } catch {
        Write-Warning "Webhook secret could not be read (it is tied to the user and machine that saved it). Re-run setup to enter it again."
        return $null
    }
}

function Send-MigrationStatus {
    param(
        [Parameter(Mandatory)][Alias('Event')][ValidateSet('run_started', 'phase_started', 'phase_completed', 'run_completed')][string]$EventName,
        [Parameter(Mandatory)]$Context,
        [string]$PhaseName,
        [int]$PhaseNumber = 0,
        [int]$PhaseTotal = 0,
        $Result,
        [string]$RunStatus,
        [int]$TimeoutSeconds = 15,
        [int]$Attempts = 3
    )
    $url = "$($Context.Settings['WebhookUrl'])"
    if ([string]::IsNullOrWhiteSpace($url)) { return }
    if (-not (Test-MigrationWebhookUrl -Url $url)) {
        Write-Warning "Status webhook not sent: the URL must be an absolute https:// URL."
        return
    }
    $secret = Get-MigrationWebhookSecret -Context $Context
    if (-not $secret) {
        Write-Warning "Status webhook not sent: no webhook secret is configured (payloads must be signed)."
        return
    }

    $payload = New-MigrationWebhookPayload -EventName $EventName -Context $Context -PhaseName $PhaseName -PhaseNumber $PhaseNumber -PhaseTotal $PhaseTotal -Result $Result -RunStatus $RunStatus
    $body = $payload | ConvertTo-Json -Depth 6 -Compress
    $timestamp = [string][DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $headers = @{
        'X-Migration-Event'     = $EventName
        'X-Migration-Timestamp' = $timestamp
        'X-Migration-Signature' = (Get-MigrationWebhookSignature -Secret $secret -Timestamp $timestamp -Body $body)
    }
    for ($try = 1; $try -le $Attempts; $try++) {
        try {
            $null = Invoke-WebRequest -Method Post -Uri $url -Headers $headers -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) -ContentType 'application/json; charset=utf-8' -TimeoutSec $TimeoutSeconds -MaximumRedirection 0 -ErrorAction Stop
            return
        } catch {
            $status = $_.Exception.Response.StatusCode.value__
            if ($try -eq $Attempts -or ($status -ge 400 -and $status -lt 500 -and $status -ne 429)) {
                $uriHost = ([System.Uri]$url).Host
                Write-Warning "Status webhook '$EventName' to $uriHost was not delivered$(if ($status) { " (HTTP $status)" }). The migration continues."
                return
            }
            Start-Sleep -Seconds ([math]::Pow(2, $try))
        }
    }
}
