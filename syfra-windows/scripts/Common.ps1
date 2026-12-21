Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$script:SyfraService = 'SyfraWindowsTerminal'
$script:SyfraProduct = 'syfra-windows'

function Assert-SyfraPlatform {
    if ([Environment]::OSVersion.Platform -ne 'Win32NT' -or -not [Environment]::Is64BitProcess -or
        $PSVersionTable.PSEdition -ne 'Desktop') { throw 'Use 64-bit Windows PowerShell 5.1.' }
    $build = [Microsoft.Win32.Registry]::GetValue(
        'HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion', 'CurrentBuildNumber', '0')
    if ([int]$build -lt 17763) { throw 'Windows Server 2019 build 17763 or later is required.' }
}

function Get-SyfraPaths {
    $programFiles = [Environment]::GetFolderPath('ProgramFiles')
    @{
        Install = Join-Path $programFiles 'Syfra'
        Data = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Syfra'
        Compiler = Join-Path ([Environment]::GetFolderPath('Windows')) 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
        ProgramFiles = $programFiles
        ServiceController = Join-Path ([Environment]::SystemDirectory) 'sc.exe'
    }
}

function Assert-NoReparsePoint([string]$Path) {
    $pathToCheck = [IO.Path]::GetFullPath($Path)
    while ($pathToCheck) {
        if (Test-Path -LiteralPath $pathToCheck) {
            $attributes = [IO.File]::GetAttributes($pathToCheck)
            if ($attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Unexpected reparse point: $pathToCheck" }
        }
        $pathToCheck = [IO.Path]::GetDirectoryName($pathToCheck)
    }
}

function Resolve-SyfraNode([string]$ReleaseRoot, [string]$NodePath) {
    $descriptor = Get-Content -LiteralPath (Join-Path $ReleaseRoot 'release.json') -Raw | ConvertFrom-Json
    $bundled = [IO.Path]::GetFullPath((Join-Path $ReleaseRoot 'runtime/node/node.exe'))
    if (-not $NodePath) { $NodePath = $bundled }
    if (-not (Test-Path -LiteralPath $NodePath -PathType Leaf)) { throw 'Missing node.exe. Extract the complete syfra-windows distribution.' }
    $node = (Get-Item -LiteralPath $NodePath).FullName
    if (-not $node.Equals($bundled, [StringComparison]::OrdinalIgnoreCase)) {
        $programFiles = (Get-SyfraPaths).ProgramFiles + [IO.Path]::DirectorySeparatorChar
        if (-not $node.StartsWith($programFiles, [StringComparison]::OrdinalIgnoreCase) -or [IO.Path]::GetFileName($node) -ine 'node.exe') {
            throw 'An external -NodePath must point to node.exe under Program Files.'
        }
    }
    Assert-NoReparsePoint $node
    # Compare the release pin before inspecting the binary. Never run it elevated to read its version.
    if ((Get-FileHash -LiteralPath $node -Algorithm SHA256).Hash -ine $descriptor.windowsNodeExecutableSha256) {
        throw 'Node runtime checksum does not match the official Windows x64 executable pinned by this release.'
    }
    $info = [Diagnostics.FileVersionInfo]::GetVersionInfo($node)
    $version = '{0}.{1}.{2}' -f $info.FileMajorPart,$info.FileMinorPart,$info.FileBuildPart
    if ($version -ne $descriptor.nodeVersion) { throw "Expected Node.js $($descriptor.nodeVersion), found $version." }
    $binary = [IO.BinaryReader]::new([IO.File]::OpenRead($node))
    try {
        if ($binary.ReadUInt16() -ne 0x5a4d) { throw 'Invalid node.exe header.' }
        $binary.BaseStream.Position = 0x3c
        $offset = $binary.ReadUInt32()
        $binary.BaseStream.Position = $offset
        if ($binary.ReadUInt32() -ne 0x4550 -or $binary.ReadUInt16() -ne 0x8664) { throw 'Expected an AMD64 node.exe.' }
    } finally { $binary.Dispose() }
    return $node
}

function Read-SyfraManifest([string]$Base) {
    $manifestPath = Join-Path $Base 'MANIFEST.sha256'
    Assert-NoReparsePoint $manifestPath
    $entries = @{}
    foreach ($line in [IO.File]::ReadAllLines($manifestPath)) {
        if ($line -notmatch '^([a-fA-F0-9]{64})  ([A-Za-z0-9._@+ /-]+)$') { throw 'Malformed package manifest.' }
        $relative = $Matches[2]
        $digest = $Matches[1]
        foreach ($part in $relative.Split('/')) {
            if (-not $part -or $part -match '[. ]$|^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(\.|$)') {
                throw "Invalid package path: $relative"
            }
        }
        if ($entries.ContainsKey($relative) -or $relative -ieq 'MANIFEST.sha256') { throw "Repeated manifest entry: $relative" }
        $entries[$relative] = $digest
    }
    foreach ($required in 'release.json','terminal/server.mjs','bundle/dist/index.html','bundle/bridges.mjs',
        'scripts/TerminalService.cs','scripts/Common.ps1','engine/probe.py','Get-SyfraStatus.ps1','Open-Syfra.ps1',
        'Install-Syfra.ps1','Test-SyfraPrerequisites.ps1','syfra.exe','Setup-SyfraPaperRuntime.ps1',
        'terminal/desktop-terminal.mjs','engine/desktop_research.py','engine/desktop_check.py','engine/paper_campaign.py','engine/monitor_control.py','terminal/monitor-host.mjs',
        'bundle/monitor/index.html','bundle/monitor/monitor.js','bundle/monitor/monitor.css','runtime/node/node.exe','runtime/node/LICENSE') {
        if (-not $entries.ContainsKey($required)) { throw "Missing package entry: $required" }
    }
    return $entries
}

function Test-SyfraFileHashes([string]$Base, [hashtable]$Entries) {
    foreach ($relative in $Entries.Keys) {
        $path = Join-Path $Base $relative
        Assert-NoReparsePoint $path
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ine $Entries[$relative]) {
            throw "Package checksum mismatch: $relative"
        }
    }
}

function Get-SyfraConfig {
    $path = Join-Path (Get-SyfraPaths).Data 'installation.json'
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw 'The Windows preview is not installed.' }
    $config = Get-Content -Raw -LiteralPath $path | ConvertFrom-Json
    if ($config.product -cne $script:SyfraProduct -or $config.mode -ne 'observation') { throw 'Unrecognized installation record.' }
    return $config
}

function Get-SyfraScm {
    Get-CimInstance -ClassName Win32_Service -Filter "Name='$script:SyfraService'"
}

function Test-SyfraTerminal([int]$Port) {
    try {
        $service = Get-SyfraScm
        if (-not $service -or $service.State -ne 'Running') { return $false }
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
        if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1') { return $false }
        $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$($listeners[0].OwningProcess)"
        if (-not $owner -or $owner.Name -ine 'node.exe' -or $owner.ParentProcessId -ne $service.ProcessId) { return $false }
        $request = [Net.HttpWebRequest]::Create("http://127.0.0.1:$Port/api/windows/status")
        $request.Proxy = $null
        $request.AllowAutoRedirect = $false
        $request.Timeout = 2000
        $request.ReadWriteTimeout = 2000
        $response = $request.GetResponse()
        try {
            $reader = [IO.StreamReader]::new($response.GetResponseStream())
            try { $health = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
            return ($health.product -ceq $script:SyfraProduct -and $health.mode -ceq 'observation' -and $health.tradingEnabled -eq $false)
        } finally { $response.Dispose() }
    } catch { return $false }
}
