$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Security
$bytes=[IO.File]::ReadAllBytes('C:\ProgramData\Syfra\operator\password.dpapi')
$password=[Text.Encoding]::ASCII.GetString([Security.Cryptography.ProtectedData]::Unprotect($bytes,$null,'LocalMachine'))
$auth='Basic '+[Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes('syfra:'+$password))
$base='http://127.0.0.1:17831'
$headers=@{Authorization=$auth}
$index=Invoke-WebRequest -UseBasicParsing -Headers $headers -Uri "$base/" -TimeoutSec 10
if($index.StatusCode -ne 200 -or $index.Content -notmatch '/assets/index-[\w-]+\.js'){throw 'Missing React application'}
$js=Invoke-WebRequest -UseBasicParsing -Headers $headers -Uri ($base+$Matches[0]) -TimeoutSec 10
if($js.StatusCode -ne 200 -or $js.RawContentLength -lt 50000){throw 'Missing application bundle'}
function Read-Api($path) {
    Invoke-RestMethod -Uri ($base+$path) -Headers $headers -TimeoutSec 45
}
$power=Read-Api '/api/syfra/power'
$control=Read-Api '/api/strategies/control'
$wallet=Read-Api '/api/execution'
$diag=Read-Api '/api/diagnostics'
$local=Invoke-RestMethod 'http://localhost:17831/healthz' -TimeoutSec 8
$hasBingX=$local.psobject.Properties['bingx'] -and $local.bingx
if($hasBingX -and $power.on){
    for($i=0;$i -lt 15;$i++){
        if($wallet.live -and $wallet.live.workerHeartbeatMs -and [math]::Abs([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()-$wallet.live.workerHeartbeatMs) -lt 15000){break}
        Start-Sleep 1
        $wallet=Read-Api '/api/execution'
    }
    if($i -eq 15){throw 'Missing BingX executor heartbeat'}
}
if(!$local.healthy -or !$power.revision -or !$wallet.paper -or (!$hasBingX -and $wallet.live) -or $null -eq $diag.entries -or ($power.on -and !$control.available)){
    throw 'Unhealthy local API'
}
[ordered]@{backend=$local.backend;frontend=$local.frontend;power=$power.on;control=$control.available
    paper=$null -ne $wallet.paper;live=$null -ne $wallet.live;diagnostics=$null -ne $diag.entries
    bingx=[bool]$hasBingX;jsBytes=$js.RawContentLength} | ConvertTo-Json
