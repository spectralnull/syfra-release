# Run once inside the operator's RDP session. The clipboard is cleared if unchanged.
$ErrorActionPreference="Stop"
Add-Type -AssemblyName System.Security
$bytes=[IO.File]::ReadAllBytes("C:\ProgramData\Syfra\operator\password.dpapi")
$plain=[Text.Encoding]::ASCII.GetString([Security.Cryptography.ProtectedData]::Unprotect($bytes,$null,"LocalMachine"))
Set-Clipboard -Value $plain
Start-Process 'http://localhost:17831'
Write-Host 'Usuario: syfra. Cole a senha no navegador em ate 60 segundos.'
Start-Sleep 60
if ((Get-Clipboard -Raw) -eq $plain) { Set-Clipboard -Value ' ' }
