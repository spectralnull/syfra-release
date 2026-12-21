param([switch]$Standalone,[string]$RequiredPools)
$ErrorActionPreference='Stop'
$principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if(!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Service installation requires an elevated session'}
$os=Get-CimInstance Win32_OperatingSystem
$disk=Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'"
$cpu=(Get-CimInstance Win32_ComputerSystem).NumberOfLogicalProcessors
$net=Get-ItemPropertyValue 'HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full' Release
$py='C:\Program Files\Python311\python.exe'
if (-not (Test-Path $py)) {throw 'Install machine CPython 3.11 x64'}
& $py -I -B -c 'import sys,sqlite3,struct; assert sys.version_info[:2]==(3,11) and struct.calcsize(chr(80))==8; print(sys.version)'
if ($LASTEXITCODE -or $disk.FileSystem -ne 'NTFS' -or [int]$os.BuildNumber -lt 17763 -or $net -lt 528040 -or
    $disk.FreeSpace -lt 12GB -or $os.FreePhysicalMemory -lt 4MB -or $cpu -lt 2) {throw 'Insufficient Windows prerequisites'}
if ($Standalone -and $RequiredPools) { throw 'Unexpected IIS list on a dedicated host' }
if (!$Standalone -and $RequiredPools -notmatch '^[a-zA-Z0-9_][a-zA-Z0-9_.-]*(,[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*$') {
    throw 'Shared host requires explicit IIS pool names'
}
$pools=@()
if(!$Standalone -or (Get-Service W3SVC -ErrorAction SilentlyContinue)){
    Import-Module WebAdministration
    $names=$RequiredPools -split ','
    if($Standalone){$names=@(Get-ChildItem IIS:\AppPools | Select-Object -ExpandProperty Name)}
    $pools=@($names | ForEach-Object {
        $state=(Get-WebAppPoolState $_).Value
        if (!$Standalone -and $state -ne 'Started') { throw "IIS pool $_ is not started" }
        [pscustomobject]@{name=$_;state=$state}
    })
}
$listener=@(Get-NetTCPConnection -State Listen -LocalPort 17831 -ErrorAction SilentlyContinue)
if($listener.Count -gt 0){
    $process=Get-CimInstance Win32_Process -Filter "ProcessId=$($listener[0].OwningProcess)"
    if($listener.Count -ne 1 -or $listener[0].LocalAddress -ne '127.0.0.1' -or
       $process.ExecutablePath -notlike 'C:\Program Files\Syfra\releases\*\runtime\node\node.exe') {throw 'Port 17831 in use'}
}
[ordered]@{standalone=[bool]$Standalone;build=$os.BuildNumber;cpu=$cpu;freeGiB=[math]::Round($disk.FreeSpace/1GB,1);
  freeMemoryMiB=[int]($os.FreePhysicalMemory/1024);net=$net;portInUse=($listener.Count -gt 0);pools=$pools
  services=@(Get-Service Syfra*,W3SVC,WAS -ErrorAction SilentlyContinue | Select-Object Name,@{n='State';e={$_.Status.ToString()}})
} | ConvertTo-Json -Depth 4
