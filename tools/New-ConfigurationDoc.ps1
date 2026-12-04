# Regenerates docs/CONFIGURATION.md from the settings schema in Migration/Migration.Settings.ps1.
param([string]$OutFile = (Join-Path (Split-Path -Parent $PSScriptRoot) 'docs/CONFIGURATION.md'))
$repo = Split-Path -Parent $PSScriptRoot
foreach ($n in 'Test-MigrationWebhookUrl') { if (-not (Get-Command $n -ErrorAction SilentlyContinue)) { Set-Item "function:global:$n" -Value { $true } } }
. (Join-Path $repo 'Migration/Migration.Settings.ps1')
$lines = [System.Collections.ArrayList]@(
    '# Configuration guide', '',
    'Generated from `Migration/Migration.Settings.ps1` by `tools/New-ConfigurationDoc.ps1`. Do not edit by hand.', '',
    'Settings are asked by the guided setup on the first run (`-Setup` to re-run, `-AdvancedSetup` to include advanced ones) and saved to',
    '`%APPDATA%\HuduMigration\settings.json` (Windows) or `~/.config/HuduMigration/settings.json`. A variable of the same name set in the session',
    '(for example by dot-sourcing a settings script, or by the GUI) overrides the file for that run. Secrets are stored encrypted for the',
    'user and machine that saved them and are never printed.', '',
    'There is no separate API for this tool; every setting is a key in the settings JSON file and, where listed, a session variable.', ''
)
$schema = Get-MigrationSettingsSchema
foreach ($sectionName in ($schema.Section | Select-Object -Unique)) {
    $section = [pscustomobject]@{ Name = $sectionName; Group = @($schema | Where-Object Section -eq $sectionName) }
    $null = $lines.Add("## $($section.Name)"); $null = $lines.Add('')
    $null = $lines.Add('| Setting (file key) | Session variable(s) | Type | Default | Asked | Purpose |')
    $null = $lines.Add('|---|---|---|---|---|---|')
    foreach ($d in $section.Group) {
        $type = if ($d.Type -eq 'Choice') { "Choice: $($d.Choices -join ' / ')" } else { $d.Type }
        $default = if ($null -eq $d.Default) { '' } elseif ($d.Default -is [bool]) { "$($d.Default)".ToLower() } else { "$($d.Default)" }
        $asked = if ($d.Advanced) { 'advanced setup' } elseif ($d.AskWhen) { 'conditional' } else { 'setup' }
        $req = if ($d.Required) { ' **Required.**' } else { '' }
        $bt = [char]96
        $vars = ($d.Variables | ForEach-Object { $bt + '$' + $_ + $bt }) -join ', '
        $null = $lines.Add("| $bt$($d.Name)$bt | $vars | $type | $default | $asked | $($d.Prompt -replace '\|', '/').$req |")
    }
    $null = $lines.Add('')
}
$null = $lines.Add('## Command-line parameters'); $null = $lines.Add('')
$null = $lines.Add('| Parameter | Purpose |'); $null = $lines.Add('|---|---|')
foreach ($p in @(
    @('-Stages', 'Run exactly these stages, even if completed before. `-ListStages` shows them.'),
    @('-Mode Full / Repair', 'Full: match, create, backfill. Repair: only items recorded as failed. (Incremental is reserved.)'),
    @('-ITGIds', 'Only these IT Glue item IDs (per stage: organizations, locations, assets, passwords, ...).'),
    @('-CompanyITGIds', 'Only items of these IT Glue organizations.'),
    @('-SettingsPath', 'Use this settings file instead of the default.'),
    @('-Setup / -AdvancedSetup', 'Re-run the guided setup.'),
    @('-LoadOnly', 'Load functions, settings and saved state; run nothing (then `Invoke-MigrationStage -Name ...`).'),
    @('-Unattended', 'Never prompt; missing settings or choices are errors.'),
    @('-NoResume', 'Run every planned stage even if completed before.'),
    @('-ListStages', 'List stages and the setting that enables each.')
)) { $null = $lines.Add("| $([char]96)$($p[0])$([char]96) | $($p[1]) |") }
$lines -join "`n" | Set-Content -LiteralPath $OutFile -Encoding utf8
"Wrote $OutFile"
