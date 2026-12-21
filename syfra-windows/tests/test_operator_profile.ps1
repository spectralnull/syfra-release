#requires -Version 5.1
[CmdletBinding()]param()
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$csc = Join-Path ([Environment]::GetFolderPath('Windows')) 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$temp = Join-Path ([IO.Path]::GetTempPath()) ('syfra-profile-proof-' + [guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($temp)
try {
    $exe = Join-Path $temp 'ProfileProof.exe'
    & $csc /nologo /target:exe /codepage:65001 /platform:x64 "/out:$exe" /r:System.Web.dll /r:System.Web.Extensions.dll /r:System.Security.dll (Join-Path $root 'desktop\OperatorSettings.cs') (Join-Path $PSScriptRoot 'OperatorProfileTest.cs')
    if ($LASTEXITCODE -ne 0) { throw 'Failed to compile profile proof.' }
    & $exe
    if ($LASTEXITCODE -ne 0) { throw 'Operator profile proof failed.' }
} finally { [IO.Directory]::Delete($temp, $true) }
