# Parse deployment scripts and exercise only the IIS selectors with local doubles.
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
foreach($file in 'preflight','install-staged','deploy'){
    $path=Join-Path $PSScriptRoot "../windows/$file.ps1"
    $issues=$null
    $tree=[System.Management.Automation.Language.Parser]::ParseFile($path,[ref]$null,[ref]$issues)
    if($issues.Count){throw $issues[0]}
}
foreach($name in 'Get-ProtectedApps','Check-Apps'){
    $node=$tree.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name},$false)
    if(!$node){throw 'Missing IIS verifier'}
    . ([scriptblock]::Create($node.Extent.Text))
}
function Get-Service { if($iis){return $true} }
function Import-Module { if(!$iis){throw 'IIS module unavailable'} }
function Get-ChildItem { [pscustomobject]@{Name='ForeignPool'}; [pscustomobject]@{Name='StoppedPool'} }
function Get-WebAppPoolState {
    if($args[0] -in @('StoppedPool',$down)){return @{Value='Stopped'}}
    return @{Value='Started'}
}
$RequiredPools=''
$Standalone=$true
$iis=$false
$down=''
$apps=@(Get-ProtectedApps)
if($apps.Count){throw 'Dedicated node requires IIS'}
Check-Apps
$iis=$true
$apps=@(Get-ProtectedApps)
if(($apps -join ',') -ne 'ForeignPool'){throw 'Existing pool lost'}
Check-Apps
$down='ForeignPool'
try {Check-Apps; throw 'Pool regression ignored'} catch {if($_.Exception.Message -notlike 'IIS pool*'){throw}}
$Standalone=$false
foreach ($invalid in '', 'AppA,,AppB', 'AppA;Other') {
    $RequiredPools=$invalid
    try {Get-ProtectedApps; throw 'Missing validation'} catch {if($_.Exception.Message -notlike 'Shared host*'){throw}}
}
$RequiredPools='AppA,AppB'
$apps=@(Get-ProtectedApps)
if(($apps -join ',') -ne $RequiredPools){throw 'Missing required pools'}
Check-Apps
$down='AppB'
try {Check-Apps; throw 'Missing shared pool ignored'} catch {if($_.Exception.Message -notlike 'IIS pool*'){throw}}
$Standalone=$true
try {Get-ProtectedApps; throw 'Conflicting options accepted'} catch {if($_.Exception.Message -notlike 'Unexpected IIS*'){throw}}
'PASS: Windows setup without IIS, existing pools, configured shared pools and stopped pool detection'
