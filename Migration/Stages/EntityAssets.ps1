# Stages: Locations, Configurations, Contacts. Asset-backed IT Glue items, matched/created through the engine.

#region Location tag helpers
function Get-LocationLayoutForTags {
    $layout = Get-HuduAssetLayouts -name $LocImportAssetLayoutName | Select-Object -First 1
    return $layout
}

function New-LocationTagFieldSpec {
    param([int]$Position)
    $layout = Get-LocationLayoutForTags
    if (-not $layout) { return $null }
    return @{ label = 'Location'; field_type = 'AssetTag'; show_in_list = 'false'; linkable_id = $layout.id; position = $Position }
}

function Get-LocationTagValue {
    # AssetTag value for the IT Glue location id, if that location was migrated.
    param($ITGLocationId)
    if ([string]::IsNullOrWhiteSpace("$ITGLocationId")) { return $null }
    $locations = if ($global:MatchedLocations) { $global:MatchedLocations } else { Get-MigrationState -Name Locations }
    if (-not $global:LocationTagLookup -or $global:LocationTagLookupCount -ne @($locations).Count) {
        $global:LocationTagLookup = @{}; foreach ($l in $locations) { $global:LocationTagLookup["$($l.ITGID)"] = $l }
        $global:LocationTagLookupCount = @($locations).Count
    }
    $loc = $global:LocationTagLookup["$ITGLocationId"]
    $id = Get-HuduIdFromRecord $loc
    if (-not $id) { return $null }
    return (@([pscustomobject]@{ id = $id; name = $loc.Name }) | ConvertTo-Json -AsArray -Compress)
}
#endregion

#region Locations
function Invoke-StageLocations {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $previous = Get-MigrationState -Name Locations
    $items = Select-InMigrationScope -Context $Context -Items (Get-ITGItemsCached -Kind Locations)
    $fields = @(
        @{ label = 'Address 1'; field_type = 'Text'; show_in_list = 'true'; position = 1 }
        @{ label = 'Address 2'; field_type = 'Text'; show_in_list = 'false'; position = 2 }
        @{ label = 'City'; field_type = 'Text'; show_in_list = 'true'; position = 3 }
        @{ label = 'Postal Code'; field_type = 'Text'; show_in_list = 'true'; position = 4 }
        @{ label = 'Region'; field_type = 'Text'; show_in_list = 'false'; position = 5 }
        @{ label = 'Country'; field_type = 'Text'; show_in_list = 'false'; position = 6 }
        @{ label = 'Phone'; field_type = 'Text'; show_in_list = 'false'; position = 7 }
        @{ label = 'Fax'; field_type = 'Text'; show_in_list = 'false'; position = 8 }
        @{ label = 'Notes'; field_type = 'RichText'; show_in_list = 'false'; position = 9 }
    )
    $map = {
        $a = $args[0].attributes
        [ordered]@{
            'Address 1' = $a.'address-1'; 'Address 2' = $a.'address-2'; 'City' = $a.city; 'Postal Code' = $a.'postal-code'
            'Region' = $a.'region-name'; 'Country' = $a.'country-name'; 'Phone' = $a.phone; 'Fax' = $a.fax; 'Notes' = $a.notes
        }
    }
    $records = Sync-MigrationAssetItems -Context $Context -Result $Result -MigrationName 'Locations' -LayoutName $LocImportAssetLayoutName -LayoutIcon $LocImportIcon `
        -LayoutFields $fields -FieldMap $map -ITGItems $items -PreviousRecords $previous -ImportEnabled ([bool]$Context.Settings['ImportLocations']) `
        -IncludeIdentityFields ([bool]$Context.Settings['IncludeITGlueID'])
    Save-MigrationState -Name Locations -Value (Merge-MigrationRecords -Existing $previous -Updates $records)
}
#endregion

#region Configurations
function Get-ConfigurationLayoutFields {
    $f = @(
        @{ label = 'Hostname'; field_type = 'Text'; show_in_list = 'true'; position = 1 }
        @{ label = 'Primary IP'; field_type = 'Text'; show_in_list = 'false'; position = 2 }
        @{ label = 'MAC Address'; field_type = 'Text'; show_in_list = 'true'; position = 3 }
        @{ label = 'Default Gateway'; field_type = 'Text'; show_in_list = 'true'; position = 4 }
        @{ label = 'Serial Number'; field_type = 'Text'; show_in_list = 'false'; position = 5 }
        @{ label = 'Asset Tag'; field_type = 'Text'; show_in_list = 'false'; position = 6 }
        @{ label = 'Position'; field_type = 'Text'; show_in_list = 'false'; position = 7 }
        @{ label = 'Installed By'; field_type = 'Text'; show_in_list = 'false'; position = 8 }
        @{ label = 'Purchased By'; field_type = 'Text'; show_in_list = 'false'; position = 9 }
        @{ label = 'Notes'; field_type = 'RichText'; show_in_list = 'false'; position = 10 }
        @{ label = 'Operating System Notes'; field_type = 'RichText'; show_in_list = 'false'; position = 11 }
        @{ label = 'Warranty Expires At'; field_type = 'Date'; expiration = 'true'; show_in_list = 'false'; position = 12 }
        @{ label = 'Installed At'; field_type = 'Date'; show_in_list = 'false'; position = 13 }
        @{ label = 'Purchased At'; field_type = 'Date'; show_in_list = 'false'; position = 14 }
        @{ label = 'Configuration Type Name'; field_type = 'Text'; show_in_list = 'false'; position = 15 }
        @{ label = 'Configuration Type Kind'; field_type = 'Text'; show_in_list = 'false'; position = 16 }
        @{ label = 'Configuration Status Name'; field_type = 'Text'; show_in_list = 'false'; position = 17 }
        @{ label = 'Manufacturer Name'; field_type = 'Text'; show_in_list = 'false'; position = 18 }
        @{ label = 'Model ID'; field_type = 'Text'; show_in_list = 'false'; position = 19 }
        @{ label = 'Operating System Name'; field_type = 'Text'; show_in_list = 'false'; position = 20 }
        @{ label = 'Model Name'; field_type = 'Text'; show_in_list = 'false'; position = 22 }
        @{ label = 'Contact Name'; field_type = 'Text'; show_in_list = 'false'; position = 23 }
    )
    $loc = New-LocationTagFieldSpec -Position 21
    if ($loc) { $f += $loc } else { Write-Host "No Hudu Locations layout yet; configurations get no Location tag field." -ForegroundColor Yellow }
    return $f
}

function Invoke-StageConfigurations {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $previous = Get-MigrationState -Name Configurations
    $items = Select-InMigrationScope -Context $Context -Items (Get-ITGItemsCached -Kind Configurations)
    $fields = Get-ConfigurationLayoutFields
    $map = {
        $a = $args[0].attributes
        $v = [ordered]@{
            'Hostname' = $a.hostname; 'Primary IP' = $a.'primary-ip'; 'MAC Address' = $a.'mac-address'; 'Default Gateway' = $a.'default-gateway'
            'Serial Number' = $a.'serial-number'; 'Asset Tag' = $a.'asset-tag'; 'Position' = $a.position; 'Installed By' = $a.'installed-by'
            'Purchased By' = $a.'purchased-by'; 'Notes' = $a.notes; 'Operating System Notes' = $a.'operating-system-notes'
            'Warranty Expires At' = (Get-CoercedDate $a.'warranty-expires-at'); 'Installed At' = (Get-CoercedDate $a.'installed-at'); 'Purchased At' = (Get-CoercedDate $a.'purchased-at')
            'Configuration Type Name' = $a.'configuration-type-name'; 'Configuration Type Kind' = $a.'configuration-type-kind'
            'Configuration Status Name' = $a.'configuration-status-name'; 'Manufacturer Name' = $a.'manufacturer-name'; 'Model ID' = $a.'model-id'
            'Operating System Name' = $a.'operating-system-name'; 'Model Name' = $a.'model-name'; 'Contact Name' = $a.'contact-name'
        }
        $tag = Get-LocationTagValue $a.'location-id'
        if ($tag) { $v['Location'] = $tag }
        $v
    }
    $prefix = "$($Context.Settings['ConPromptPrefix'])"
    $records = [System.Collections.ArrayList]@()
    if ($true -eq $Context.Settings['SplitConfigurations']) {
        foreach ($group in ($items | Group-Object { "$($_.attributes.'configuration-type-name')" })) {
            $name = "$prefix$($group.Name)"
            $r = Sync-MigrationAssetItems -Context $Context -Result $Result -MigrationName $name -LayoutName $name -LayoutIcon $ConfigImportIcon `
                -LayoutFields $fields -FieldMap $map -ITGItems @($group.Group) -PreviousRecords $previous -ImportEnabled ([bool]$Context.Settings['ImportConfigurations']) `
                -IncludeIdentityFields ([bool]$Context.Settings['IncludeITGlueID'])
            foreach ($x in $r) { $null = $records.Add($x) }
        }
    } else {
        $name = "$prefix$ConfigMigrationName"
        $r = Sync-MigrationAssetItems -Context $Context -Result $Result -MigrationName 'Configurations' -LayoutName $name -LayoutIcon $ConfigImportIcon `
            -LayoutFields $fields -FieldMap $map -ITGItems $items -PreviousRecords $previous -ImportEnabled ([bool]$Context.Settings['ImportConfigurations']) `
            -IncludeIdentityFields ([bool]$Context.Settings['IncludeITGlueID'])
        foreach ($x in $r) { $null = $records.Add($x) }
    }
    Save-MigrationState -Name Configurations -Value (Merge-MigrationRecords -Existing $previous -Updates $records)
}
#endregion

#region Contacts
function Invoke-StageContacts {
    param([Parameter(Mandatory)]$Context, [Parameter(Mandatory)]$Result)
    $previous = Get-MigrationState -Name Contacts
    $items = Select-InMigrationScope -Context $Context -Items (Get-ITGItemsCached -Kind Contacts)
    $fields = @(
        @{ label = 'First Name'; field_type = 'Text'; show_in_list = 'true'; position = 1 }
        @{ label = 'Last Name'; field_type = 'Text'; show_in_list = 'false'; position = 2 }
        @{ label = 'Title'; field_type = 'Text'; show_in_list = 'true'; position = 3 }
        @{ label = 'Contact Type'; field_type = 'Text'; show_in_list = 'true'; position = 4 }
        @{ label = 'Important'; field_type = 'Text'; show_in_list = 'false'; position = 6 }
        @{ label = 'Notes'; field_type = 'RichText'; show_in_list = 'false'; position = 7 }
        @{ label = 'Emails'; field_type = 'RichText'; show_in_list = 'false'; position = 8 }
        @{ label = 'Phones'; field_type = 'RichText'; show_in_list = 'false'; position = 9 }
    )
    $loc = New-LocationTagFieldSpec -Position 5
    if ($loc) { $fields += $loc }
    $map = {
        $a = $args[0].attributes
        $v = [ordered]@{
            'First Name' = $a.'first-name'; 'Last Name' = $a.'last-name'; 'Title' = $a.title; 'Contact Type' = $a.'contact-type-name'
            'Important' = "$($a.important)"; 'Notes' = $a.notes
            'Emails' = ($a.'contact-emails' | ConvertTo-Html -Fragment | Out-String)
            'Phones' = ($a.'contact-phones' | ConvertTo-Html -Fragment | Out-String)
        }
        $tag = Get-LocationTagValue $a.'location-id'
        if ($tag) { $v['Location'] = $tag }
        $v
    }
    $records = Sync-MigrationAssetItems -Context $Context -Result $Result -MigrationName 'Contacts' -LayoutName $ConImportAssetLayoutName -LayoutIcon $ConImportIcon `
        -LayoutFields $fields -FieldMap $map -ITGItems $items -PreviousRecords $previous -ImportEnabled ([bool]$Context.Settings['ImportContacts']) `
        -IncludeIdentityFields ([bool]$Context.Settings['IncludeITGlueID'])
    Save-MigrationState -Name Contacts -Value (Merge-MigrationRecords -Existing $previous -Updates $records)
}
#endregion

# Locations/Configurations/Contacts always run (to match existing Hudu items for tags and relations); creation follows Import* settings.
Register-MigrationStage -Number 20 -Name Locations -Function Invoke-StageLocations -Requires @('Companies') -Produces @('Locations') -Description 'Match / create locations'
Register-MigrationStage -Number 40 -Name Configurations -Function Invoke-StageConfigurations -Requires @('Companies', 'Locations') -Produces @('Configurations') -Description 'Match / create configurations'
Register-MigrationStage -Number 50 -Name Contacts -Function Invoke-StageContacts -Requires @('Companies', 'Locations') -Produces @('Contacts') -Description 'Match / create contacts'
