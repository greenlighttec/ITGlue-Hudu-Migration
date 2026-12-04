# Loads the migration runtime without any API modules, with stub Hudu/IT Glue commands that tests mock.
$repo = Split-Path -Parent $PSScriptRoot

# Stubs so Pester can mock commands that normally come from HuduAPI / ITGlueAPIv2.
function global:New-HuduAsset { param([Alias('company_id')]$CompanyId, [Alias('asset_layout_id')]$AssetLayoutId, $Name, [array]$Fields) }
function global:Set-HuduAsset { [CmdletBinding()] param([Alias('asset_id')]$Id, [Alias('company_id')]$CompanyId, [Alias('asset_layout_id')]$AssetLayoutId, $Name, [array]$Fields) }
function global:New-HuduCompany { [CmdletBinding()] param($Name, $Nickname, [Alias('company_type')]$CompanyType, $Notes, [Parameter(ValueFromRemainingArguments)]$Rest) }
function global:New-HuduPassword { [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingUsernameAndPasswordParams', '', Justification = 'Mirrors the HuduAPI cmdlet signature for mocking')] [CmdletBinding()] param($Name, [Alias('company_id')]$CompanyId, [Alias('passwordable_type')]$PasswordableType, [Alias('passwordable_id')]$PasswordableId,
    [Alias('in_portal')]$InPortal, $Password, [Alias('otp_secret')]$OTPSecret, $URL, $Username, $Description) }
function global:New-HuduRelation { [CmdletBinding()] param($Description, [Alias('fromable_type')]$FromableType, [Alias('fromable_id')]$FromableID, [Alias('toable_type')]$ToableType, [Alias('toable_id')]$ToableID) }
foreach ($name in @(
    'Get-HuduAssetLayouts', 'Set-HuduAssetLayout', 'New-HuduAssetLayout', 'Get-HuduAssets', 'New-HuduAsset', 'Set-HuduAsset', 'Set-HuduAssetArchive',
    'Get-HuduLists', 'Set-HuduList', 'New-HuduList', 'Get-HuduApiKey', 'Get-HuduBaseURL', 'Get-HuduCompanies', 'New-HuduCompany', 'Get-HuduWebsites', 'New-HuduWebsite',
    'Get-HuduPasswords', 'New-HuduPassword', 'New-HuduRelation', 'Get-ITGlueOrganizations', 'Get-ITGlueLocations', 'Get-CoercedDate'
)) {
    if (-not (Get-Command -Name $name -ErrorAction SilentlyContinue)) {
        Set-Item -Path "function:global:$name" -Value ([scriptblock]::Create('param([Parameter(ValueFromRemainingArguments)]$rest) $null'))
    }
}

. (Join-Path $repo 'Public/Sync-HuduLayoutFields.ps1')
. (Join-Path $repo 'Migration/Migration.Core.ps1')
. (Join-Path $repo 'Migration/Migration.Webhook.ps1')
. (Join-Path $repo 'Migration/Migration.Settings.ps1')
. (Join-Path $repo 'Migration/Migration.Engine.ps1')
. (Join-Path $repo 'Migration/Stages/_Shared.ps1')

function New-TestHuduAsset {
    param([int]$Id, [string]$Name, [int]$CompanyId = 10, [int]$LayoutId = 5, [hashtable]$Fields = @{})
    [pscustomobject]@{
        id = $Id; name = $Name; company_id = $CompanyId; asset_layout_id = $LayoutId; url = "https://hudu.example/a/$Id"
        fields = @($Fields.GetEnumerator() | ForEach-Object { [pscustomobject]@{ label = $_.Key; value = $_.Value } })
    }
}

function New-TestITGItem {
    param([string]$Id, [string]$Name, [string]$OrgId = '100', [hashtable]$Extra = @{})
    $attrs = [ordered]@{ name = $Name; 'organization-id' = $OrgId; 'organization-name' = 'Org'; 'resource-url' = "https://itg.example/$OrgId/x/$Id"; archived = $false }
    foreach ($k in $Extra.Keys) { $attrs[$k] = $Extra[$k] }
    [pscustomobject]@{ id = $Id; type = 'test'; attributes = [pscustomobject]$attrs }
}
