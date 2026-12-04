# Renders docs/SECURITY.md from docs/security-controls.yaml (requires the powershell-yaml module).
param([string]$Repo = (Split-Path -Parent $PSScriptRoot))
if (-not (Get-Module -ListAvailable powershell-yaml)) { throw "Install-Module powershell-yaml -Scope CurrentUser" }
Import-Module powershell-yaml
$data = Get-Content -Raw (Join-Path $Repo 'docs/security-controls.yaml') | ConvertFrom-Yaml
$out = [System.Collections.ArrayList]@('# Security controls', '', 'Generated from `docs/security-controls.yaml` by `tools/New-SecurityDoc.ps1`. States alignment, not certification.', '',
    '| ID | Control | Protects | Implementation | Layer | Test |', '|---|---|---|---|---|---|')
foreach ($c in $data.controls) { $null = $out.Add("| $($c.id) | $($c.name) | $($c.protects) | $($c.implementation) | $($c.layer) | $($c.test) |") }
$null = $out.Add(''); $null = $out.Add('## Alignment matrix'); $null = $out.Add('')
$null = $out.Add('| ID | OWASP ASVS | OWASP API Top 10 | NIST CSF 2.0 | CIS v8 | SOC 2 TSC | ISO 27001:2022 Annex A |'); $null = $out.Add('|---|---|---|---|---|---|---|')
foreach ($c in $data.controls) { $a = $c.alignment; $null = $out.Add("| $($c.id) | $($a.asvs) | $($a.api_top10) | $($a.nist_csf) | $($a.cis_v8) | $($a.soc2) | $($a.iso27001) |") }
$out -join "`n" | Set-Content (Join-Path $Repo 'docs/SECURITY.md') -Encoding utf8
"Wrote docs/SECURITY.md"
