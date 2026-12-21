#requires -Version 5.1
[CmdletBinding(DefaultParameterSetName='Terminal')]
param(
    [Parameter(Mandatory,ParameterSetName='Monitor')]
    [ValidatePattern('^(paper|(bybit/(mainnet|testnet)|bingx/(mainnet|vst))/[A-Za-z0-9_-]{1,64})$')]
    [string]$MonitorScope,
    [Parameter(Mandatory,ParameterSetName='Monitor')][string]$StateDirectory,
    [Parameter(Mandatory,ParameterSetName='Monitor')][string]$PythonPath
)
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
Assert-SyfraPlatform
$record = Join-Path (Get-SyfraPaths).Data 'installation.json'
$config = if (Test-Path -LiteralPath $record -PathType Leaf) { Get-SyfraConfig } else { $null }
if ($config -and [IO.Path]::GetFullPath($config.release) -ine [IO.Path]::GetFullPath($PSScriptRoot)) {
    $manifestHash = (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot 'MANIFEST.sha256') -Algorithm SHA256).Hash
    if ([IO.Path]::GetFileName($config.release) -ine $manifestHash) { $config = $null }
}
$chrome = Join-Path (Get-SyfraPaths).ProgramFiles 'Google\Chrome\Application\chrome.exe'
if ($PSCmdlet.ParameterSetName -eq 'Terminal') {
    if (-not $config) { throw 'Open syfra.exe in the extracted folder or install the terminal service.' }
    if (-not (Test-SyfraTerminal ([int]$config.port))) { throw 'Local terminal unavailable. Run Get-SyfraStatus.ps1.' }
    $url = "http://127.0.0.1:$($config.port)/"
    if (Test-Path -LiteralPath $chrome -PathType Leaf) { Start-Process -FilePath $chrome -ArgumentList $url }
    else { Start-Process -FilePath $url }
    return
}

$nodePath = if ($config -and $config.PSObject.Properties['nodeSource'] -and $config.nodeSource -eq 'external') { $config.nodePath } else { $null }
$node = Resolve-SyfraNode -ReleaseRoot $PSScriptRoot -NodePath $nodePath
$python = (Get-Item -LiteralPath $PythonPath).FullName
if ([IO.Path]::GetFileName($python) -ine 'python.exe') { throw 'Select python.exe from the native runtime venv.' }
$state = (Get-Item -LiteralPath $StateDirectory -ErrorAction Stop).FullName
if (-not [IO.Directory]::Exists($state)) { throw 'Expected an existing native state directory.' }
Assert-NoReparsePoint $state
$hostScript = Join-Path $PSScriptRoot 'terminal\monitor-host.mjs'

# Chrome only receives a file path. The one-use URL is delivered over the child stdout
# pipe into a directory accessible to this Windows identity, never as a process argument.
$dir = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) ('Syfra-' + [guid]::NewGuid().ToString())
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true,$false)
$acl.SetOwner($sid)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
    $sid,'FullControl','ContainerInherit, ObjectInherit','None','Allow'))
[void][IO.Directory]::CreateDirectory($dir, $acl)
$launchFile = Join-Path $dir 'monitor.html'
try {
    & $node $hostScript --scope $MonitorScope --state $state --python $python | ForEach-Object {
        if ($_ -cnotmatch '^http://127\.0\.0\.1:[0-9]{1,5}/#ticket=[0-9a-f]{64}$') { throw 'Invalid Flow launcher response.' }
        $content = '<!doctype html><meta name="referrer" content="no-referrer"><meta http-equiv="refresh" content="0;url=' + $_ + '">'
        [IO.File]::WriteAllText($launchFile,$content)
        if (Test-Path -LiteralPath $chrome -PathType Leaf) {
            Start-Process -FilePath $chrome -ArgumentList ('"' + $launchFile + '"')
        } else { Start-Process -FilePath $launchFile }
        Write-Host 'Flow opened for this operator. Keep this PowerShell session open while using Flow.'
    }
    if ($LASTEXITCODE -ne 0) { throw 'Native Flow session terminated unexpectedly.' }
} finally {
    if ([IO.File]::Exists($launchFile)) { [IO.File]::Delete($launchFile) }
    [IO.Directory]::Delete($dir)
}
