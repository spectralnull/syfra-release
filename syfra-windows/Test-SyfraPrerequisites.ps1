#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$NodePath, [string]$PythonPath, [string]$EngineWheel,
    [ValidatePattern('^[0-9a-fA-F]{64}$')][string]$EngineSha256, [string]$EngineReport
)
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
Assert-SyfraPlatform
if (-not (Test-Path -LiteralPath (Get-SyfraPaths).Compiler -PathType Leaf)) { throw 'Missing .NET Framework x64 compiler.' }
$manifest = Read-SyfraManifest $PSScriptRoot
Test-SyfraFileHashes $PSScriptRoot $manifest
$node = Resolve-SyfraNode -ReleaseRoot $PSScriptRoot -NodePath $NodePath
$engine = 'Not verified'
if ($EngineWheel -or $EngineSha256 -or $PythonPath -or $EngineReport) {
    if (-not ($EngineWheel -and $EngineSha256 -and $PythonPath)) {
        throw 'For the engine proof supply -PythonPath, -EngineWheel and -EngineSha256.'
    }
    if (-not $EngineReport) { $EngineReport = Join-Path ([IO.Path]::GetTempPath()) ("syfra-engine-proof-" + [Guid]::NewGuid() + '.json') }
    $python = (Get-Item -LiteralPath $PythonPath).FullName
    $wheel = (Get-Item -LiteralPath $EngineWheel).FullName
    & $python (Join-Path $PSScriptRoot 'engine\probe.py') --wheel $wheel --sha256 $EngineSha256 --report $EngineReport | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "Engine proof blocked. Inspect $EngineReport" }
    $engine = "Passed; report: $EngineReport"
}
[pscustomobject]@{
    Terminal = 'Ready for observation'
    Node = $node
    NodeVersion = (Get-Content -LiteralPath (Join-Path $PSScriptRoot 'release.json') -Raw | ConvertFrom-Json).nodeVersion
    PackageFilesVerified = $manifest.Count
    Engine = $engine
    Factory = 'Paper starts from the desktop after the native engine proof'
    LiveExecution = 'Disabled'
}
