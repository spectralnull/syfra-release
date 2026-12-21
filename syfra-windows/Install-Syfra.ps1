#requires -Version 5.1
#requires -RunAsAdministrator
[CmdletBinding()]
param(
    [ValidateRange(1,1024)][int]$FactoryWorkers = 4,
    [ValidateSet('BingX','Bybit','Paper')][string]$ExecutionVenue = 'BingX',
    [ValidateRange(1024,65535)][int]$Port = 17831,
    [string]$NodePath
)
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
Assert-SyfraPlatform
$paths = Get-SyfraPaths
$sourceEntries = Read-SyfraManifest $PSScriptRoot
Test-SyfraFileHashes $PSScriptRoot $sourceEntries
if (-not (Test-Path -LiteralPath $paths.Compiler -PathType Leaf)) { throw 'Missing .NET Framework x64 compiler.' }
$releaseInfo = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'release.json') -Raw | ConvertFrom-Json
if ($releaseInfo.mode -ne 'observe' -or $releaseInfo.nodeVersion -notmatch '^\d+\.\d+\.\d+$' -or
    $sourceEntries['runtime/node/node.exe'] -ine $releaseInfo.windowsNodeExecutableSha256) { throw 'Incompatible release descriptor.' }
$manifestName = 'MANIFEST.sha256'
$manifestHash = (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $manifestName) -Algorithm SHA256).Hash.ToLowerInvariant()
$releases = Join-Path $paths.Install 'releases'
$release = Join-Path $releases $manifestHash
$marker = Join-Path $paths.Install 'syfra-windows-installation-v1'
$statePath = Join-Path $paths.Data 'installation.json'
foreach ($path in $paths.Install,$paths.Data,$releases,$release,$marker,$statePath) { Assert-NoReparsePoint $path }
$marked = Test-Path -LiteralPath $marker -PathType Leaf
if ($marked -and [IO.File]::ReadAllText($marker) -cne $script:SyfraProduct) { throw 'Foreign Windows installer marker.' }
Assert-NoReparsePoint (Join-Path $paths.Install 'install.lock')
if (-not $marked -and ((Test-Path -LiteralPath $paths.Install) -or (Test-Path -LiteralPath $paths.Data))) {
    throw 'An existing Syfra directory has no Windows installer marker. Check its ownership before installing.'
}
[void][IO.Directory]::CreateDirectory($paths.Install)
$lock = [IO.File]::Open((Join-Path $paths.Install 'install.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
try {
    if (-not $marked) { [IO.File]::WriteAllText($marker, $script:SyfraProduct) }
    if (-not (Test-Path -LiteralPath $paths.Data)) {
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        $admins = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
        $acl.SetOwner($admins)
        foreach ($sid in 'S-1-5-18','S-1-5-32-544','S-1-5-32-545','S-1-5-19') {
            $perm = if ($sid -in 'S-1-5-18','S-1-5-32-544') { 'FullControl' } else { 'ReadAndExecute' }
            $rule = [Security.AccessControl.FileSystemAccessRule]::new(
                [Security.Principal.SecurityIdentifier]::new($sid), $perm, 'ContainerInherit, ObjectInherit', 'None', 'Allow')
            $acl.AddAccessRule($rule)
        }
        [void][IO.Directory]::CreateDirectory($paths.Data, $acl)
    }
    # ProgramData permits ordinary users to create new subdirectories on a clean host.
    # Refuse a precreated or replaced data directory before writing as administrator.
    $dataAcl = Get-Acl -LiteralPath $paths.Data
    $trusted = 'S-1-5-18','S-1-5-32-544'
    if ($dataAcl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $trusted) {
        throw 'Unexpected owner of the Windows installation state directory.'
    }
    $readOnly = [Security.AccessControl.FileSystemRights]'ReadAndExecute, Synchronize'
    foreach ($rule in $dataAcl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $trusted -and
            ([int]$rule.FileSystemRights -band (-bnot [int]$readOnly))) {
            throw 'Another identity has write access to the Windows installation state directory.'
        }
    }
    if ([IO.File]::Exists($statePath)) {
        $old = Get-SyfraConfig
        if (-not $PSBoundParameters.ContainsKey('FactoryWorkers')) { $FactoryWorkers = $old.factoryWorkers }
        if (-not $PSBoundParameters.ContainsKey('ExecutionVenue')) { $ExecutionVenue = $old.executionVenue }
        if (-not $PSBoundParameters.ContainsKey('Port')) { $Port = $old.port }
        if (-not $PSBoundParameters.ContainsKey('NodePath') -and $old.PSObject.Properties['nodeSource'] -and $old.nodeSource -eq 'external') {
            $NodePath = $old.nodePath
        }
    }
    if ($FactoryWorkers -gt [Environment]::ProcessorCount) { Write-Warning 'Requested workers exceed logical processors.' }
    $service = Get-SyfraScm
    $expectedPrefix = [regex]::Escape('"' + $releases + '\')
    if ($service -and ((-not $marked) -or $service.PathName -notmatch ('^' + $expectedPrefix + '[0-9a-f]{64}\\SyfraWindowsTerminal\.exe" ') -or
        $service.StartName -ine 'NT AUTHORITY\LocalService')) {
        throw 'A service with the same name is owned by another installation.'
    }
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
    if ($listeners.Count -and -not (Test-SyfraTerminal $Port)) { throw "Port $Port is already used. Choose another -Port." }
    [void][IO.Directory]::CreateDirectory($releases)
    if (-not (Test-Path -LiteralPath $release)) {
        $stage = Join-Path $releases ([Guid]::NewGuid().ToString())
        [void][IO.Directory]::CreateDirectory($stage)
        try {
            foreach ($relative in (@($sourceEntries.Keys) + $manifestName)) {
                $dest = Join-Path $stage $relative
                [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dest))
                [IO.File]::Copy((Join-Path $PSScriptRoot $relative), $dest)
            }
            Test-SyfraFileHashes $stage $sourceEntries
            if ((Get-FileHash -LiteralPath (Join-Path $stage $manifestName) -Algorithm SHA256).Hash -ine $manifestHash) {
                throw 'Package manifest changed during installation.'
            }
            $exe = Join-Path $stage 'SyfraWindowsTerminal.exe'
            $source = Join-Path $stage 'scripts\TerminalService.cs'
            & $paths.Compiler /nologo /target:exe /platform:x64 /reference:System.ServiceProcess.dll "/out:$exe" $source | Out-Host
            if ($LASTEXITCODE -ne 0) { throw 'Compiling the Windows terminal service failed.' }
            [IO.Directory]::Move($stage, $release)
        } finally {
            if ([IO.Directory]::Exists($stage)) { [IO.Directory]::Delete($stage, $true) }
        }
    } else {
        Test-SyfraFileHashes $release $sourceEntries
    }
    $node = Resolve-SyfraNode -ReleaseRoot $release -NodePath $NodePath
    $serviceHost = Join-Path $release 'SyfraWindowsTerminal.exe'
    Assert-NoReparsePoint $serviceHost
    if (-not [IO.File]::Exists($serviceHost)) { throw 'Installed release is missing its service executable.' }
    $server = Join-Path $release 'terminal\server.mjs'
    $bundle = Join-Path $release 'bundle'
    $image = '"{0}" "{1}" "{2}" "{3}" {4}' -f $serviceHost,$node,$server,$bundle,$Port
    $previousImage = if ($service) { $service.PathName } else { $null }
    $wasRunning = $service -and $service.State -eq 'Running'
    $created = $false
    $changed = $false
    try {
        if (-not $service) {
            $argsCreate = @{
                Name=$script:SyfraService; DisplayName='Syfra Windows terminal'; PathName=$image
                ServiceType=[byte]16; ErrorControl=[byte]1; StartMode='Automatic'
                DesktopInteract=$false; StartName='NT AUTHORITY\LocalService'
            }
            $result = Invoke-CimMethod -ClassName Win32_Service -MethodName Create -Arguments $argsCreate
            if ($result.ReturnValue -ne 0) { throw "SCM Create failed: $($result.ReturnValue)" }
            $created = $true
        } elseif ($previousImage -cne $image) {
            Stop-Service -Name $script:SyfraService
            $result = Invoke-CimMethod -InputObject $service -MethodName Change -Arguments @{ PathName=$image }
            if ($result.ReturnValue -ne 0) { throw "SCM Change failed: $($result.ReturnValue)" }
            $changed = $true
        }
        & $paths.ServiceController failure $script:SyfraService reset= 86400 actions= restart/5000/restart/15000/restart/30000 | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'SCM recovery configuration failed.' }
        Start-Service -Name $script:SyfraService
        $deadline = [DateTime]::UtcNow.AddSeconds(25)
        while (-not (Test-SyfraTerminal $Port)) {
            if ([DateTime]::UtcNow -ge $deadline) { throw 'SCM started but the loopback terminal did not become ready.' }
            Start-Sleep -Milliseconds 300
        }
        $config = [ordered]@{
            product=$script:SyfraProduct; version=$releaseInfo.version; mode='observation'; port=$Port
            factoryWorkers=$FactoryWorkers; numericThreadsPerWorker=1; executionVenue=$ExecutionVenue
            release=$release; nodePath=$node; nodeSource=$(if ($NodePath) { 'external' } else { 'bundled' })
        }
        $temp = Join-Path $paths.Data ([Guid]::NewGuid().ToString() + '.tmp')
        try {
            [IO.File]::WriteAllText($temp, ($config | ConvertTo-Json))
            if ([IO.File]::Exists($statePath)) { [IO.File]::Replace($temp, $statePath, [NullString]::Value) }
            else { [IO.File]::Move($temp, $statePath) }
        } finally { if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) } }
    } catch {
        if ($created) {
            Stop-Service -Name $script:SyfraService -ErrorAction SilentlyContinue
            $null = Invoke-CimMethod -InputObject (Get-SyfraScm) -MethodName Delete
        } elseif ($changed) {
            Stop-Service -Name $script:SyfraService -ErrorAction SilentlyContinue
            $revert = Invoke-CimMethod -InputObject (Get-SyfraScm) -MethodName Change -Arguments @{ PathName=$previousImage }
            if ($revert.ReturnValue -ne 0) { Write-Warning 'SCM could not restore the previous service command.' }
        }
        if ($wasRunning -and (Get-Service $script:SyfraService).Status -eq 'Stopped') { Start-Service $script:SyfraService }
        elseif ($service -and -not $wasRunning) { Stop-Service $script:SyfraService -ErrorAction SilentlyContinue }
        throw
    }
    # A browser activation can only open the native research editor. The launcher
    # accepts one fixed URI and requires the operator to submit and review a thesis.
    try {
        $classes = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('SOFTWARE\Classes', $true)
        $protocol = $null
        $cmd = $null
        try {
            $protocol = $classes.OpenSubKey('syfra-windows', $true)
            if ($protocol -and $protocol.GetValue('SyfraOwner') -cne $script:SyfraProduct) {
                throw 'The syfra-windows protocol belongs to a different application.'
            }
            if (-not $protocol) { $protocol = $classes.CreateSubKey('syfra-windows') }
            $protocol.SetValue('SyfraOwner',$script:SyfraProduct)
            $protocol.SetValue('','URL:syfra Windows')
            $protocol.SetValue('URL Protocol','')
            $cmd = $protocol.CreateSubKey('shell\open\command')
            $cmd.SetValue('', ('"{0}" "%1"' -f (Join-Path $release 'syfra.exe')))
        } finally {
            if ($cmd) { $cmd.Close() }
            if ($protocol) { $protocol.Close() }
            if ($classes) { $classes.Close() }
        }
    } catch { Write-Warning ('Browser shortcuts unavailable. Open 3:flow or /pesquisa in syfra.exe. ' + $_.Exception.Message) }
    # Publish the shortcut after committing the installed release and configuration.
    # A shortcut failure cannot roll back the running service. Keep unrelated shortcuts.
    try {
        $desktop = [Environment]::GetFolderPath('CommonDesktopDirectory')
        if (-not $desktop -or -not [IO.Directory]::Exists($desktop)) { throw 'Public desktop is unavailable.' }
        $link = Join-Path $desktop 'syfra.lnk'
        $launcher = Join-Path $release 'syfra.exe'
        Assert-NoReparsePoint $link
        Assert-NoReparsePoint $launcher
        $shell = New-Object -ComObject WScript.Shell
        $owned = $false
        if ([IO.File]::Exists($link)) {
            $oldLink = $shell.CreateShortcut($link)
            $owned = $oldLink.Description -ceq 'syfra Windows desktop' -and
                $oldLink.TargetPath -match ('^' + [regex]::Escape($releases + '\') + '[a-f0-9]{64}\\syfra\.exe$')
            if (-not $owned) { throw 'An existing syfra.lnk belongs to a different application.' }
        }
        $tempLink = Join-Path $desktop ([guid]::NewGuid().ToString() + '.lnk')
        try {
            $shortcut = $shell.CreateShortcut($tempLink)
            $shortcut.TargetPath = $launcher
            $shortcut.WorkingDirectory = $release
            $shortcut.IconLocation = $launcher + ',0'
            $shortcut.Description = 'syfra Windows desktop'
            $shortcut.Save()
            if ($owned) { [IO.File]::Replace($tempLink, $link, [NullString]::Value) }
            else { [IO.File]::Move($tempLink, $link) }
        } finally { if ([IO.File]::Exists($tempLink)) { [IO.File]::Delete($tempLink) } }
    } catch { Write-Warning ("Desktop shortcut skipped. Open " + $release + "\syfra.exe. " + $_.Exception.Message) }
} finally { $lock.Dispose() }
& (Join-Path $release 'Get-SyfraStatus.ps1')
