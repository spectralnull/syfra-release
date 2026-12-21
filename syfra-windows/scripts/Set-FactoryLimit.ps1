#requires -Version 5.1
#requires -RunAsAdministrator
# Changes a resource limit only, never the release pointer or the trading state.
param([Parameter(Mandatory)][ValidateRange(1,2)][int]$Cores, [switch]$Apply)
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$homeDir='C:\ProgramData\Syfra'
$limitFile="$homeDir\config\limits.txt"
$units=@('SyfraSupervisor','SyfraWindowsTerminal')
function Assert-IdlePanel {
    param($power,$wallet,$control)
    $now=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    if(!$power.on -or $power.incomplete -or $power.jobs -ne 0 -or $power.targets.factory -ne 0 -or
       $power.targets.monitor -ne 0 -or $power.targets.execution -ne 1 -or !$control.available -or $control.intent -or
       $wallet.liveError -or $wallet.paperError -or !$wallet.live.windowsBingx -or
       $null -eq $wallet.paper.wallets -or $null -eq $wallet.live.accounts -or
       [math]::Abs($now-$wallet.live.workerHeartbeatMs) -gt 15000) { throw 'Service busy or status incomplete' }
    foreach($w in $wallet.paper.wallets){
        if($w.positions -ne 0 -or $w.pendingEntries){throw 'Paper exposure'}
    }
    foreach($a in $wallet.live.accounts){
        if($a.mode -ne 'observe' -or !$a.connected -or $a.error -or $a.entryHold -or $a.authorizedPolicyRef -or
           $a.campaignId -or [math]::Abs($now-$a.lastReconciledMs) -gt 30000 -or
           $null -eq $a.positions -or $null -eq $a.orders -or $null -eq $a.unattributedOpenOrders -or
           @($a.positions).Count -or @($a.orders).Count -or @($a.unattributedOpenOrders).Count -or
           @($a.manualTickets).Count) { throw 'Account active, unreconciled or not empty' }
    }
}
function Assert-IdleSupervisor {
    $s=Get-Content "$homeDir\state\windows-status.json" -Raw|ConvertFrom-Json
    if ($s.phase -ne 'on' -or $s.errors.Count -or !$s.workers.execution -or
        @($s.workers.psobject.Properties).Count -ne 1 -or
        [math]::Abs([DateTimeOffset]::UtcNow.ToUnixTimeSeconds()-$s.at) -gt 15 -or
        (Get-ChildItem "$homeDir\exchange" -File |Where-Object Extension -in '.req','.run')){throw 'Supervisor busy'}
    $check=@'
import os, sqlite3, json, sys
from pathlib import Path
from contextlib import closing
p=Path(sys.argv[1])
for db in p.rglob("control.sqlite3"):
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as c:
        row=c.execute("select policy from commands order by revision desc limit 1").fetchone()
        if row and json.loads(row[0]).get("intent"): sys.exit(1)
for db in p.rglob("requests.sqlite3"):
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as c:
        if c.execute("select 1 from requests where status in ('received','interpreting','interpreted') limit 1").fetchone():sys.exit(1)
        if c.execute("select 1 from research_live_starts where status='pending' limit 1").fetchone():sys.exit(1)
for task in p.rglob("research/databank-tests/*.json"):
    if json.loads(task.read_bytes()).get("status") in ("queued","running"):sys.exit(1)
'@
    $check|& $install.python -I -B - "$homeDir\state"
    if($LASTEXITCODE){throw 'Campaign, research or command pending, or status unavailable'}
}
function Start-IfStopped($name){
    $svc=Get-Service $name
    if($svc.Status -eq 'StopPending'){$svc.WaitForStatus('Stopped',[TimeSpan]::FromSeconds(30))}
    if((Get-Service $name).Status -eq 'Stopped'){Start-Service $name}
}
$mutex=[Threading.Mutex]::new($false,'Global\SyfraWindowsDeployment')
$owned=$false
try{
    $owned=$mutex.WaitOne(0)
    if(!$owned){throw 'Deployment in progress'}
    $install=Get-Content "$homeDir\installation.json" -Raw|ConvertFrom-Json
    if($install.backend -notmatch '^\d{14}-[a-f0-9]{12}$' -or $install.maintenance){throw 'Release unavailable'}
    $folder="C:\Program Files\Syfra\releases\$($install.backend)"
    foreach($name in $units){
        $s=Get-CimInstance Win32_Service -Filter "Name='$name'"
        if($s.StartName -ne ('NT SERVICE\'+$name) -or $s.State -ne 'Running' -or !$s.PathName.Contains($folder)){throw 'Unexpected service'}
    }
    $before=[IO.File]::ReadAllLines($limitFile)
    if($before.Count -ne 4 -or $before[0] -notmatch '^[1-8]$'){throw 'Unexpected limits format'}
    if([int]$before[0] -eq $Cores) {Write-Output "Already configured $Cores";return}
    $original=(Get-FileHash $limitFile).Hash
    . "$folder\deployment\windows\smoke.ps1" |Out-Null
    Assert-IdlePanel $power $wallet $control
    Assert-IdleSupervisor
    Write-Output "Verified idle state. Current $($before[0]), requested $Cores"
    if(!$Apply){return}
    $id=[guid]::NewGuid().ToString('N')
    $copy="$homeDir\backups\factory-limits-$id.txt"
    $tmp="$limitFile.$id"
    $after=$before.Clone()
    $after[0]=[string]$Cores
    [IO.File]::WriteAllLines($tmp,[string[]]$after)
    try{
        Stop-Service SyfraWindowsTerminal
        Assert-IdleSupervisor
        if((Get-FileHash $limitFile).Hash -ne $original){throw 'Concurrent change'}
        [IO.File]::Replace($tmp,$limitFile,$copy)
        Write-Output "Backup $copy"
        try{
            Restart-Service SyfraSupervisor
            Start-IfStopped SyfraWindowsTerminal
        }catch{
            [IO.File]::Replace($copy,$limitFile,$tmp)
            Restart-Service SyfraSupervisor
            throw
        }
    }finally{
        try{Start-IfStopped SyfraSupervisor}finally{Start-IfStopped SyfraWindowsTerminal}
    }
    if(([IO.File]::ReadAllLines($limitFile) -join ',') -ne ($after -join ',')){throw 'Limits changed'}
    for($i=0;$i -lt 30;$i++){
        try{if((Invoke-RestMethod http://127.0.0.1:17831/healthz -TimeoutSec 3).healthy){break}}catch{}
        Start-Sleep 1
    }
    & "$folder\deployment\windows\smoke.ps1"
    Write-Output "Applied factory limit $Cores"
}finally{
    if($owned){$mutex.ReleaseMutex()}
    $mutex.Dispose()
}
