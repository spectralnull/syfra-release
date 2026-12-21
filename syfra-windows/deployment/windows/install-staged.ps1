#requires -Version 5.1
#requires -RunAsAdministrator
# Run only the copy extracted from the independently verified archive in Program Files.
param([Parameter(Mandatory)][ValidatePattern('^[0-9]{14}-[a-f0-9]{12}$')][string]$ReleaseId,
      [Parameter(Mandatory)][ValidatePattern('^[a-f0-9]{64}$')][string]$Hash)
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$zip=Join-Path $PSScriptRoot "$ReleaseId.zip"
if((Get-FileHash -LiteralPath $zip).Hash -ne $Hash){throw 'Unexpected RDP package'}
if((Split-Path $PSScriptRoot -Parent) -ne $env:ProgramFiles -or (Get-Item $PSScriptRoot).Attributes -band [IO.FileAttributes]::ReparsePoint){
    throw 'Use a fresh protected staging directory in Program Files'
}
[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12
function Get-VerifiedFile($address,$file,$expected) {
    Invoke-WebRequest -UseBasicParsing -Uri $address -OutFile $file -TimeoutSec 240
    if((Get-FileHash -LiteralPath $file).Hash -ne $expected){throw "Unexpected download: $file"}
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive=[IO.Compression.ZipFile]::OpenRead($zip)
try{
    foreach($item in 'preflight.ps1','deploy.ps1','install-codex.ps1','smoke.ps1'){
        $member=$archive.GetEntry("deployment/windows/$item")
        if(!$member){throw 'Missing installer'}
        [IO.Compression.ZipFileExtensions]::ExtractToFile($member,(Join-Path $PSScriptRoot $item))
    }
}finally{$archive.Dispose()}
if(!(Test-Path 'C:\Program Files\Python311\python.exe')){
    $installer=Join-Path $PSScriptRoot 'python-3.11.9-amd64.exe'
    Get-VerifiedFile 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe' $installer '5ee42c4eee1e6b4464bb23722f90b45303f79442df63083f05322f1785f5fdde'
    $sig=Get-AuthenticodeSignature $installer
    if($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'CN=Python Software Foundation'){throw 'Invalid Python publisher'}
    $p=Start-Process -FilePath $installer -Wait -PassThru -ArgumentList '/quiet /norestart InstallAllUsers=1 PrependPath=0 Include_launcher=0 Include_test=0 AssociateFiles=0 Shortcuts=0'
    if($p.ExitCode){throw "Python installer returned $($p.ExitCode). No reboot requested."}
}
& "$PSScriptRoot\preflight.ps1" -Standalone
$exe='C:\Program Files\Syfra\tools\codex.exe'
if(!(Test-Path $exe) -or !(Test-Path 'C:\Program Files\Syfra\tools\codex-code-mode-host.exe')){
    $package=Join-Path $PSScriptRoot 'cli.tgz'
    Get-VerifiedFile 'https://registry.npmjs.org/@openai/codex/-/codex-0.178.0-win32-x64.tgz' $package 'f46df8a75169eb560dc97aad9d1d70dd25a485a92327d876e22920607ea4f440'
    $member='package/vendor/x86_64-pc-windows-msvc/bin/codex.exe'
    $helper='package/vendor/x86_64-pc-windows-msvc/bin/codex-code-mode-host.exe'
    & "$env:windir\System32\tar.exe" -xzf $package -C $PSScriptRoot $member $helper
    if($LASTEXITCODE){throw 'Cannot unpack Codex CLI'}
    $exe=Join-Path $PSScriptRoot $member
}
& "$PSScriptRoot\deploy.ps1" -Action full -ReleaseId $ReleaseId -Hash $Hash -Standalone -EnableBingX
& "$PSScriptRoot\install-codex.ps1" -Source $exe
. "$PSScriptRoot\smoke.ps1"
foreach($name in 'mainnet','vst'){
    $listing=$wallet.live.catalogs.$name
    [pscustomobject]@{environment=$name;status=$listing.status;pairs=@($listing.symbols).Count;error=$listing.lastError}
}
Write-Host 'Verify current coverage and account eligibility before any campaign. No trading authorization was issued.'
