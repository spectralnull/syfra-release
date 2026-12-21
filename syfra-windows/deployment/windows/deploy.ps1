#requires -Version 5.1
param([ValidateSet('full','frontend','rollback')][string]$Action,
      [ValidatePattern('^[0-9]{14}-[a-f0-9]{12}$')][string]$ReleaseId,
      [ValidatePattern('^[a-f0-9]{64}$')][string]$Hash,[switch]$EnableBingX,[switch]$Standalone,[string]$RequiredPools,
      [ValidatePattern('^[0-9]{14}-[a-f0-9]{12}$')][string]$TransferObservedFrom)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$program='C:\Program Files\Syfra'
$data='C:\ProgramData\Syfra'
$pointer="$data\installation.json"
$units=@('SyfraSupervisor','SyfraWindowsTerminal')
$utf8=[Text.UTF8Encoding]::new($false)
function Get-TextHash($text) {
    return [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($utf8.GetBytes($text))).Replace('-','').ToLowerInvariant()
}
function Assert-Unit($svc) {
    if ($svc.StartName -ne ('NT SERVICE\'+$svc.Name) -or
        $svc.PathName -notmatch '^"C:\\Program Files\\Syfra\\services\\[0-9]{14}-[a-f0-9]{12}\\SyfraHost.exe" '){
        throw 'Service name belongs to another installation'
    }
}
function Save-Pointer($obj){
    $tmp="$pointer.$([guid]::NewGuid()).tmp"
    [IO.File]::WriteAllText($tmp,($obj | ConvertTo-Json -Depth 5),$utf8)
    if(Test-Path $pointer){[IO.File]::Replace($tmp,$pointer,"$data\backups\$([guid]::NewGuid()).json")}
    else{[IO.File]::Move($tmp,$pointer)}
}
function Confirm-Release($dir,$id){
    $manifest=Get-Content "$dir\manifest.json" -Raw -Encoding UTF8 | ConvertFrom-Json
    if($manifest.releaseId -cne $id -or $manifest.product -cne 'syfra-windows' -or $manifest.platform -cne 'win-x64' -or
       $manifest.stateSchema -ne 1 -or $manifest.runtime.algomaker -ne '0.0.223'){throw 'Incompatible release'}
    $members=@($manifest.files.psobject.Properties)
    if(@(Get-ChildItem $dir -Recurse -Force -File).Count -ne ($members.Count+1)) {throw 'Unexpected files'}
    foreach($member in $members) {
        if($member.Name -notmatch '^[A-Za-z0-9/@+_. -]+$' -or $member.Name -match '(^/|(^|/)\.\.?(/|$))' -or
           (Get-FileHash -LiteralPath (Join-Path $dir $member.Name)).Hash -ne $member.Value){throw "Invalid member $($member.Name)"}
    }
    return $manifest
}
function Test-Health($next) {
    for($i=0;$i -lt 35;$i++){
        try {
            $health=Invoke-RestMethod -Uri http://127.0.0.1:17831/healthz -TimeoutSec 3
            if($health.healthy -and $health.backend -eq $next.backend -and $health.frontend -eq $next.frontend){return}
        }catch{}
        Start-Sleep 1
    }
    throw 'Terminal or supervisor heartbeat missing'
}
function Stop-Units {
    foreach($name in 'SyfraWindowsTerminal','SyfraSupervisor'){
        $s=Get-CimInstance Win32_Service -Filter "Name='$name'"
        if($s){ Assert-Unit $s; Stop-Service $name -ErrorAction Stop }
    }
}
function Switch-Release($next) {
    $folder="$program\releases\$($next.backend)"
    foreach($name in $units){ Set-Unit $name $folder $next.python }
    if($next -isnot [Collections.IDictionary] -and !$next.psobject.Properties['bingx']){ $next|Add-Member NoteProperty bingx $false }
    Initialize-Access
    $linkPath="$data\Abrir Syfra.lnk"
    $shortcut=(New-Object -ComObject WScript.Shell).CreateShortcut($linkPath)
    $shortcut.TargetPath="$env:windir\System32\WindowsPowerShell\v1.0\powershell.exe"
    $shortcut.Arguments='-NoProfile -ExecutionPolicy Bypass -File "'+$folder+'\deployment\windows\open.ps1"'
    $shortcut.WorkingDirectory=$data
    $shortcut.Save()
    $link=[IO.File]::ReadAllBytes($linkPath)
    $link[21]=$link[21] -bor 0x20 # RunAsUser flag, prompt for elevation if necessary.
    [IO.File]::WriteAllBytes($linkPath,$link)
    $login="$folder\deployment\windows\login-codex.ps1"
    foreach($label in 'Conectar Codex','Conectar Codex por codigo'){
        $linkPath="$data\$label.lnk"
        if(Test-Path $login){
            $shortcut=(New-Object -ComObject WScript.Shell).CreateShortcut($linkPath)
            $shortcut.TargetPath="$env:windir\System32\WindowsPowerShell\v1.0\powershell.exe"
            $shortcut.Arguments='-NoProfile -ExecutionPolicy Bypass -File "'+$login+'"'
            if($label -like '*codigo'){$shortcut.Arguments+=' -Device'}
            $shortcut.WorkingDirectory=$data
            $shortcut.Save()
            $link=[IO.File]::ReadAllBytes($linkPath)
            $link[21]=$link[21] -bor 0x20
            [IO.File]::WriteAllBytes($linkPath,$link)
        }elseif(Test-Path $linkPath){
            $prior=(New-Object -ComObject WScript.Shell).CreateShortcut($linkPath)
            if($prior.Arguments -like '*\Syfra\releases\*\deployment\windows\login-codex.ps1*'){[IO.File]::Delete($linkPath)}
        }
    }
    $tokenLink="$data\Token de execucao.lnk"
    if($next.bingx){
        $script="$folder\deployment\windows\execution-token.ps1"
        if(!(Test-Path $script)){throw 'Missing local authorization tool'}
        $shortcut=(New-Object -ComObject WScript.Shell).CreateShortcut($tokenLink)
        $shortcut.TargetPath="$env:windir\System32\WindowsPowerShell\v1.0\powershell.exe"
        $shortcut.Arguments='-NoProfile -ExecutionPolicy Bypass -File "'+$script+'"'
        $shortcut.WorkingDirectory=$data
        $shortcut.Save()
        $link=[IO.File]::ReadAllBytes($tokenLink)
        $link[21]=$link[21] -bor 0x20
        [IO.File]::WriteAllBytes($tokenLink,$link)
    }elseif(Test-Path $tokenLink){
        $prior=(New-Object -ComObject WScript.Shell).CreateShortcut($tokenLink)
        if($prior.Arguments -like '*\Syfra\releases\*\deployment\windows\execution-token.ps1*'){[IO.File]::Delete($tokenLink)}
    }
    Save-Pointer $next
    foreach($name in $units){ Start-Service $name }
}
function Get-ProtectedApps {
    if ($Standalone -and $RequiredPools) { throw 'Unexpected IIS list on a dedicated host' }
    if (!$Standalone -and $RequiredPools -notmatch '^[a-zA-Z0-9_][a-zA-Z0-9_.-]*(,[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*$') {
        throw 'Shared host requires explicit IIS pool names'
    }
    if($Standalone -and !(Get-Service W3SVC -ErrorAction SilentlyContinue)){return}
    Import-Module WebAdministration
    if(!$Standalone){return ($RequiredPools -split ',')}
    foreach($pool in Get-ChildItem IIS:\AppPools){
        if((Get-WebAppPoolState $pool.Name).Value -eq 'Started'){$pool.Name}
    }
}
function Check-Apps {
    foreach($app in $apps){if ((Get-WebAppPoolState $app).Value -ne 'Started'){throw "IIS pool $app is not started"}}
}

$mutex=[Threading.Mutex]::new($false,'Global\SyfraWindowsDeployment')
try { $owned=$mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned=$true }
if(!$owned){throw 'Another deployment is running'}
try {
    $apps=@(Get-ProtectedApps)
    Check-Apps
    foreach($dir in $program,$data) {
        if(Test-Path $dir){
            if(((Get-Item $dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                !(Test-Path "$dir\syfra-windows.v1")){throw "Unmanaged path $dir"}
        } else {
            [void][IO.Directory]::CreateDirectory($dir)
            if ($dir -eq $data){
                & icacls.exe $dir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
                if($LASTEXITCODE){throw 'Cannot protect data'}
            }
            [IO.File]::WriteAllText("$dir\syfra-windows.v1",'1')
        }
    }
    foreach($dir in "$program\releases","$program\services","$data\backups"){[void][IO.Directory]::CreateDirectory($dir)}
    foreach($name in $units){
        $svc=Get-CimInstance Win32_Service -Filter "Name='$name'"
        if($svc){Assert-Unit $svc}
    }
    $old=$null
    if(Test-Path $pointer){$old=Get-Content $pointer -Raw | ConvertFrom-Json}
    if($Action -eq 'rollback'){
        if(!$old -or !$old.previous){throw 'No rollback candidate'}
        $ReleaseId=$old.previous.backend
    }
    if($ReleaseId -notmatch '^[0-9]{14}-[a-f0-9]{12}$'){throw 'Invalid release'}
    $dir="$program\releases\$ReleaseId"
    if($Action -ne 'rollback'){
        $zip="$PSScriptRoot\$ReleaseId.zip"
        if(!$Hash -or (Get-FileHash $zip).Hash -ne $Hash){throw 'Transfer SHA-256 mismatch'}
        if(!(Test-Path $dir)){
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            $stage="$program\releases\stage-$([guid]::NewGuid())"
            [IO.Compression.ZipFile]::ExtractToDirectory($zip,$stage)
            $null=Confirm-Release $stage $ReleaseId
            [IO.Directory]::Move($stage,$dir)
        }
    }
    $manifest=Confirm-Release $dir $ReleaseId
    . "$dir\deployment\windows\install.ps1"
    $previous=$null
    $wasBingX=$old -and $old.psobject.Properties['bingx'] -and $old.bingx
    $useBingX=$EnableBingX -or $wasBingX
    if($Action -eq 'rollback'){ $useBingX=$old.previous.psobject.Properties['bingx'] -and $old.previous.bingx }
    if($old){
        $previous=@{backend=$old.backend;frontend=$old.frontend;python=$old.python;bingx=[bool]$wasBingX}
        if($old.schema -ne $manifest.stateSchema){throw 'Incompatible state'}
    }
    $visual=$Action -eq 'frontend' -or ($old -and $ReleaseId -eq $old.backend -and
        ($Action -eq 'rollback' -or (!$old.maintenance -and $old.frontend -ne $ReleaseId)))
    $transferArgs=@()
    if($TransferObservedFrom){
        if($Action -ne 'full' -or !$Standalone -or !$wasBingX -or $old.maintenance -or
           $TransferObservedFrom -cne $old.backend -or $old.backend -eq $ReleaseId){
            throw 'Observation transfer requires the exact current BingX release and a new full deployment'
        }
        $transferArgs=@($TransferObservedFrom)
    }
    if($visual){
        if(!$old){throw 'Install backend first'}
        $ui=if($Action -eq 'rollback'){$old.previous.frontend}else{$ReleaseId}
        $assets=Confirm-Release "$program\releases\$ui" $ui
        if($assets.backendSha256 -ne $old.backendSha256){throw 'Backend changed. Full update required'}
        if($ui -eq $old.frontend){Test-Health $old; return}
        $next=$old.psobject.Copy()
        $next.previous=$previous
        $next.frontend=$ui
    } else {
        if($old -and $old.backend -eq $ReleaseId -and !$old.maintenance -and $useBingX -eq $wasBingX){
            # Recover an interrupted deployment after pointer replacement without
            # restarting a healthy process or changing the worker power intent.
            foreach($name in $units){
                $service=Get-CimInstance Win32_Service -Filter "Name='$name'"
                Assert-Unit $service
                if(!$service.PathName.Contains("\services\$ReleaseId\")){throw 'Unexpected service release'}
                if($service.State -eq 'Stopped'){Start-Service $name}
            }
            Test-Health $old
            & "$dir\deployment\windows\smoke.ps1"
            Write-Host 'Already installed'
            return
        }
        $python=Initialize-Runtime $dir $manifest
        $exeDir="$program\services\$ReleaseId"
        [void][IO.Directory]::CreateDirectory($exeDir)
        & "$env:windir\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe /platform:x64 /reference:System.ServiceProcess.dll "/out:$exeDir\SyfraHost.exe" "$dir\deployment\service\Service.cs"
        if($LASTEXITCODE){throw 'Service compilation failed'}
        $ui=if($Action -eq 'rollback'){$old.previous.frontend}else{$ReleaseId}
        if($ui -ne $ReleaseId -and (Confirm-Release "$program\releases\$ui" $ui).backendSha256 -ne $manifest.backendSha256){throw 'Incompatible fallback assets'}
        $next=[ordered]@{schema=1;version=$manifest.version;backend=$ReleaseId;frontend=$ui;python=$python;mode='paper';bingx=[bool]$useBingX
                          backendSha256=$manifest.backendSha256;previous=$previous;maintenance=$false}
        $guard="$dir\deployment\service\guard.py"
        if($Action -eq 'rollback' -and $wasBingX){$guard="$program\releases\$($old.backend)\deployment\service\guard.py"}
        $priorPolicy=& $python -I -B -X utf8 $guard "$data\state" $dir preflight @transferArgs
        if($LASTEXITCODE){throw 'Operation active or incompatible. No services changed.'}
    }
    $stopping=$false
    $bridge=$false
    try {
        if($visual){Save-Pointer $next}
        else {
            if($old){
                $maintenance=$old.psobject.Copy()
                $maintenance.maintenance=$true
                Save-Pointer $maintenance
            }
            if($TransferObservedFrom){
                $fenced=& $python -I -B -X utf8 $guard "$data\state" $dir fenced @transferArgs
                if($LASTEXITCODE -or $priorPolicy -cne $fenced){throw 'Observation changed during maintenance fence'}
            }
            $stopping=$true
            Stop-Units
            $stoppedPolicy=& $python -I -B -X utf8 $guard "$data\state" $dir stopped @transferArgs
            if($LASTEXITCODE -or $priorPolicy -cne $stoppedPolicy){throw 'State changed before stop'}
            if($TransferObservedFrom){
                $alerts=Get-CimInstance Win32_Service -Filter "Name='SyfraPositionAlerts'"
                if($alerts -and $alerts.State -eq 'Running'){
                    if($alerts.StartMode -ne 'Auto' -or !$alerts.PathName.StartsWith('"C:\Program Files\Syfra\position-alerts-')){
                        throw 'Unexpected alert service'
                    }
                    $bridge=$true
                    Set-Service -Name SyfraPositionAlerts -StartupType Disabled
                    Stop-Service -Name SyfraPositionAlerts -ErrorAction Stop
                }
            }
            Switch-Release $next
        }
        Test-Health $next
        & "$dir\deployment\windows\smoke.ps1"
        Check-Apps
        Write-Host "Syfra Windows $($next.version) $($next.backend) HTTP 127.0.0.1:17831"
    }catch{
        if($stopping){Stop-Units}
        if($old){
            if($stopping){Switch-Release $old}else{Save-Pointer $old}
            if($bridge){
                Set-Service -Name SyfraPositionAlerts -StartupType Automatic
                Start-Service -Name SyfraPositionAlerts
            }
            Test-Health $old
        }
        throw
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
