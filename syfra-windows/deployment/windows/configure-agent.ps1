#requires -RunAsAdministrator
param([Parameter(Mandatory)][ValidateSet('codex','claude')][string]$Provider)
$ErrorActionPreference='Stop'
$folder='C:\ProgramData\Syfra\agents'
if(!(Test-Path "C:\Program Files\Syfra\tools\$Provider.exe")){throw 'Install the authorized native CLI first'}
[void][IO.Directory]::CreateDirectory($folder)
& icacls.exe $folder /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' 'NT SERVICE\SyfraSupervisor:(OI)(CI)RX' | Out-Null
if($LASTEXITCODE){throw 'Cannot set agent ACL'}
Add-Type -AssemblyName System.Security
$secret=Read-Host "API key for $Provider" -AsSecureString
$bytes=[Text.Encoding]::UTF8.GetBytes([Net.NetworkCredential]::new('agent',$secret).Password)
try {
    $protected=[Security.Cryptography.ProtectedData]::Protect($bytes,$null,'LocalMachine')
    [IO.File]::WriteAllBytes("$folder\$Provider.dpapi",$protected)
}finally{[Array]::Clear($bytes,0,$bytes.Length); $secret.Dispose()}
[IO.File]::WriteAllText("C:\ProgramData\Syfra\config\$Provider.configured",'1')
