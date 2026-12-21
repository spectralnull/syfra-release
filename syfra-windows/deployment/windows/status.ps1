$ErrorActionPreference='Stop'
$base='C:\ProgramData\Syfra'
if (!(Test-Path "$base\installation.json")) { Write-Output 'Syfra Windows not installed'; exit 0 }
$current=Get-Content "$base\installation.json" -Raw | ConvertFrom-Json
$status=Get-Content "$base\state\windows-status.json" -Raw | ConvertFrom-Json
$release=Get-Content "C:\Program Files\Syfra\releases\$($current.backend)\manifest.json" -Raw | ConvertFrom-Json
$versions=@{}
foreach($p in $release.sources.psobject.Properties){
    $versions[$p.Name]=@{version=$p.Value.version;revision=$p.Value.revision;contentSha256=$p.Value.contentSha256;dirty=$p.Value.dirty}
}
[ordered]@{
    current=$current; runtime=$release.runtime; versions=$versions
    services=@(Get-CimInstance Win32_Service -Filter "Name='SyfraWindowsTerminal' OR Name='SyfraSupervisor'" |
        Select-Object Name,State,StartMode,StartName,ProcessId)
    supervisor=$status
    processes=@(Get-CimInstance Win32_Process -Filter "Name='SyfraHost.exe' OR Name='python.exe' OR Name='node.exe'" |
        Where-Object {$_.ExecutablePath -like 'C:\Program Files\Syfra\*' -or $_.ProcessId -eq $status.pid} |
        Select-Object Name,ProcessId,SessionId,@{n='MiB';e={[math]::Round($_.WorkingSetSize/1MB,1)}})
    freeGiB=[math]::Round((Get-PSDrive C).Free/1GB,1)
    stateMiB=[math]::Round((Get-ChildItem "$base\state" -Recurse -File | Measure-Object Length -Sum).Sum/1MB,2)
    http=(Invoke-RestMethod http://127.0.0.1:17831/healthz -TimeoutSec 10)
} | ConvertTo-Json -Depth 6
