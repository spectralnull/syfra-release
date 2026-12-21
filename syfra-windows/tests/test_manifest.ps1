# PowerShell 5.1+; filesystem-only regression, also runs on PowerShell 7 on Linux.
$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts/Common.ps1')
$root = Join-Path ([IO.Path]::GetTempPath()) ('syfra-manifest-test-' + [Guid]::NewGuid())
[void][IO.Directory]::CreateDirectory($root)
try {
    $files = 'release.json','terminal/server.mjs','bundle/dist/index.html','bundle/bridges.mjs',
        'scripts/TerminalService.cs','scripts/Common.ps1','engine/probe.py','Get-SyfraStatus.ps1',
        'Open-Syfra.ps1','Install-Syfra.ps1','Test-SyfraPrerequisites.ps1','bundle/dist/file with spaces.png',
        'syfra.exe','Setup-SyfraPaperRuntime.ps1','terminal/desktop-terminal.mjs','engine/desktop_research.py','engine/desktop_check.py','engine/paper_campaign.py',
        'engine/monitor_control.py','terminal/monitor-host.mjs','bundle/monitor/index.html','bundle/monitor/monitor.js','bundle/monitor/monitor.css',
        'runtime/node/node.exe','runtime/node/LICENSE'
    $lines = foreach ($file in $files) {
        $path = Join-Path $root $file
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
        [IO.File]::WriteAllText($path, $file)
        (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash + '  ' + $file
    }
    $manifestPath = Join-Path $root 'MANIFEST.sha256'
    [IO.File]::WriteAllLines($manifestPath, [string[]]$lines)
    $entries = Read-SyfraManifest $root
    Test-SyfraFileHashes $root $entries
    [IO.File]::WriteAllLines($manifestPath, [string[]]($lines -notmatch '  runtime/node/node\.exe$'))
    $rejected = $false
    try { $null = Read-SyfraManifest $root } catch { $rejected = $true }
    if (-not $rejected) { throw 'Accepted a release with no private runtime.' }
    foreach ($badPath in '../escape','/absolute','C:/drive','bundle/NUL','bundle/./file','bundle//file','bundle/file.') {
        [IO.File]::WriteAllLines($manifestPath, [string[]]($lines + (('f' * 64) + '  ' + $badPath)))
        $rejected = $false
        try { $null = Read-SyfraManifest $root } catch { $rejected = $true }
        if (-not $rejected) { throw "Accepted invalid path: $badPath" }
    }
    [IO.File]::WriteAllLines($manifestPath, [string[]]($lines + $lines[0].ToUpperInvariant()))
    $rejected = $false
    try { $null = Read-SyfraManifest $root } catch { $rejected = $true }
    if (-not $rejected) { throw 'Accepted a Windows case-insensitive duplicate.' }
    [IO.File]::WriteAllText((Join-Path $root 'terminal/server.mjs'), 'changed')
    $rejected = $false
    try { Test-SyfraFileHashes $root $entries } catch { $rejected = $true }
    if (-not $rejected) { throw 'Accepted a changed file.' }
    'Manifest validation passed.'
} finally { [IO.Directory]::Delete($root, $true) }
