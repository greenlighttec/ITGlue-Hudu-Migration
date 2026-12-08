# Regenerates docs/CONFIGURATION.md from the settings schema in Migration/Migration.Settings.ps1.
param([string]$OutFile = (Join-Path (Split-Path -Parent $PSScriptRoot) 'docs/CONFIGURATION.md'))
$repo = Split-Path -Parent $PSScriptRoot
foreach ($n in 'Test-MigrationWebhookUrl') { if (-not (Get-Command $n -ErrorAction SilentlyContinue)) { Set-Item "function:global:$n" -Value { $true } } }
. (Join-Path $repo 'Migration/Migration.Settings.ps1')
$lines = [System.Collections.ArrayList]@(
    '# Configuration guide', '',
    'Generated from `Migration/Migration.Settings.ps1` by `tools/New-ConfigurationDoc.ps1`. Do not edit by hand.', '',
    'Every setting is set in the guided setup: it runs the first time you start the script, and afterwards from the menu',
    '(**4) Change settings**, then a section, or "Everything, including advanced options"). Answers are saved to',
    '`%APPDATA%\HuduMigration\settings.json` (Windows) or `~/.config/HuduMigration/settings.json`. Secrets are stored',
    'encrypted for the user and machine that saved them and are never printed. There are no other places to configure the',
    'migration: no environment variables, no settings scripts, no command-line options (except `-Unattended` for scheduled runs).', ''
)
$schema = Get-MigrationSettingsSchema
foreach ($sectionName in ($schema.Section | Select-Object -Unique)) {
    $section = [pscustomobject]@{ Name = $sectionName; Group = @($schema | Where-Object Section -eq $sectionName) }
    $null = $lines.Add("## $($section.Name)"); $null = $lines.Add('')
    $null = $lines.Add('| Setting | Type | Default | Asked | Purpose |')
    $null = $lines.Add('|---|---|---|---|---|')
    foreach ($d in $section.Group) {
        $type = if ($d.Type -eq 'Choice') { "Choice: $($d.Choices -join ' / ')" } else { $d.Type }
        $default = if ($null -eq $d.Default) { '' } elseif ($d.Default -is [bool]) { "$($d.Default)".ToLower() } else { "$($d.Default)" }
        $asked = if ($d.Advanced) { 'Everything / advanced' } elseif ($d.AskWhen) { 'when it applies' } else { 'always' }
        $req = if ($d.Required) { ' **Required.**' } else { '' }
        $bt = [char]96
        $vars = ($d.Variables | ForEach-Object { $bt + '$' + $_ + $bt }) -join ', '
        $null = $lines.Add("| $bt$($d.Name)$bt | $type | $default | $asked | $($d.Prompt -replace '\|', '/').$req |")
    }
    $null = $lines.Add('')
}
$null = $lines.Add('## Menu'); $null = $lines.Add('')
foreach ($m in @(
    '1) **Start / continue the migration**: every enabled stage that has not completed yet, in order. Use it again after a stop or failure to carry on.',
    '2) **Run specific stages**: pick stages by number or name; choose whether to only retry failed items; optionally limit to some companies (by name or IT Glue organization ID) or IT Glue item IDs.',
    '3) **Fix failed items**: lists stages with failed items and retries only those.',
    '4) **Change settings**: one section at a time, or everything including advanced options.',
    '5) **Open the manual actions report**.',
    '0) **Exit**: functions and state stay loaded in the PowerShell window.'
)) { $null = $lines.Add("- $m") }
$null = $lines.Add(''); $null = $lines.Add('The status table above the menu shows every stage, its last result, and how many items need fixing.')
$null = $lines.Add(''); $null = $lines.Add('`-Unattended` (scheduled runs) skips the menu and runs option 1 without prompting; settings must already be complete.')
$lines -join "`n" | Set-Content -LiteralPath $OutFile -Encoding utf8
"Wrote $OutFile"
