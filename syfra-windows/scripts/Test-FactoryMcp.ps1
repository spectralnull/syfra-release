#requires -Version 5.1
#requires -RunAsAdministrator
# Use a dedicated powershell.exe -NoProfile -File process.
param([ValidateSet('http','codex','host')][string]$Mode='http')
$ErrorActionPreference='Stop'
$homeS='C:\ProgramData\Syfra'
$install=Get-Content "$homeS\installation.json" -Raw|ConvertFrom-Json
$root="C:\Program Files\Syfra\releases\$($install.backend)"
if ($install.backend -notmatch '^\d{14}-[a-f0-9]{12}$' -or $install.maintenance) {throw 'Invalid release'}
$py=$install.python
$env:SYFRA_HOME=$homeS
$env:SYFRA_RUNTIME="$root\runtime\zustmme"
$env:SYFRA_CAMPAIGN_SCOPE='paper'
$env:SYFRA_FACTORY_WORKERS=[IO.File]::ReadAllLines("$homeS\config\limits.txt")[0]
$env:ALGOMAKER_PYTHON=$py
$env:QUANTINSIGHT_ROOT="$root\runtime\quantinsight"
$env:PYTHONPATH="$root\deployment\service;$root\engine;$root\runtime\syfra;$env:SYFRA_RUNTIME;$root\runtime\quantinsight\src"
$env:PYTHONUTF8='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$env:PATH="$(Split-Path $py);$root\runtime\node;$env:windir\System32;$env:windir"
Set-Location "$root\runtime\syfra"

$env:MM_DATA_HOME="$homeS\profile\AlgoMaker"
$env:PYTHONNOUSERSITE='1'
$probeOptions=@()
if ($Mode -ne 'http') { $probeOptions += $Mode }
& $py -B "$PSScriptRoot\probe_factory_mcp.py" @probeOptions
if ($LASTEXITCODE) {throw 'Factory MCP verification failed'}
