#requires -RunAsAdministrator
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Security
$data='C:\ProgramData\Syfra'
$session=Get-Content "$data\installation.json" -Raw|ConvertFrom-Json
if(!$session.bingx){throw 'BingX unavailable'}
$bytes=[IO.File]::ReadAllBytes("$data\operator\execution.dpapi")
$plain=[Text.Encoding]::ASCII.GetString([Security.Cryptography.ProtectedData]::Unprotect($bytes,$null,'LocalMachine'))
Set-Clipboard -Value $plain
Write-Host 'Token local copiado. Cole apenas no campo de autorizacao do Syfra. Nao compartilhe.'
try {Start-Sleep 60} finally {
    if((Get-Clipboard -Raw) -ceq $plain){Set-Clipboard -Value ' '}
    $plain=$null
}
