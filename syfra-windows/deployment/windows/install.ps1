# Runs only from a verified, read-only release under Program Files.
function Initialize-Runtime($release,$manifest) {
    $engine=$manifest.runtime.engineSha256
    $lock=$manifest.runtime.lockSha256
    $qi=$manifest.sources.quantinsight.contentSha256
    $key=Get-TextHash "$engine/$lock/$qi/311/v1"
    $runtime="$program\runtime\$($key.Substring(0,20))"
    $venv="$runtime\venv"
    $python="$venv\Scripts\python.exe"
    $name="mm_engine-$($manifest.runtime.algomaker)-cp311-cp311-win_amd64.whl"
    $wheel="$runtime\$name"
    if(!(Test-Path "$runtime\ready")){
        if(Test-Path $runtime){ Move-Item $runtime "$runtime.failed-$([guid]::NewGuid().ToString('N'))" }
        [void][IO.Directory]::CreateDirectory($runtime)
        [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12
        $ProgressPreference='SilentlyContinue'
        Invoke-WebRequest -UseBasicParsing -Uri "https://algomakers.com/claude/$name" -OutFile $wheel -TimeoutSec 180
        if ((Get-FileHash $wheel).Hash -ne $engine){throw 'AlgoMaker SHA-256 mismatch'}
        & 'C:\Program Files\Python311\python.exe' -I -B -m venv $venv
        if($LASTEXITCODE){throw 'venv failed'}
        & $python -I -B "$release\engine\paper_campaign.py" _probe --wheel $wheel --sha256 $engine --check-wheel | Out-Host
        if($LASTEXITCODE){throw 'Invalid engine wheel'}
        $pip=@('-I','-m','pip','--isolated','--disable-pip-version-check','install','--no-input','--no-deps','--no-warn-script-location','--progress-bar','off')
        & $python @pip --only-binary=:all: --index-url https://pypi.org/simple --require-hashes -r "$release\deployment\requirements.lock" | Out-Host
        if ($LASTEXITCODE) {throw 'Windows dependency resolution failed'}
        & $python @pip --no-index $wheel | Out-Host
        if ($LASTEXITCODE) {throw 'Engine installation failed'}
        Copy-Item "$release\runtime\quantinsight" "$runtime\quantinsight" -Recurse
        & $python @pip --index-url https://pypi.org/simple "$runtime\quantinsight" | Out-Host
        if ($LASTEXITCODE) {throw 'QuantInsight installation failed'}
        & $python -I -m pip --isolated --disable-pip-version-check check | Out-Host
        if ($LASTEXITCODE) {throw 'Inconsistent venv'}
        [IO.File]::WriteAllText("$runtime\ready",$key)
    }
    if ((Get-FileHash $wheel).Hash -ne $engine -or [IO.File]::ReadAllText("$runtime\ready") -ne $key){throw 'Runtime cache mismatch'}
    $env:OPENBLAS_NUM_THREADS='1'
    $env:OMP_NUM_THREADS='1'
    $env:MM_DATA_HOME="$runtime\proof"
    [void][IO.Directory]::CreateDirectory($env:MM_DATA_HOME)
    & $python -I -B -X utf8 "$release\engine\paper_campaign.py" _probe --wheel $wheel --sha256 $engine --report "$runtime\proof\$($manifest.releaseId).json" | Out-Host
    if($LASTEXITCODE){throw 'Windows native proof failed'}
    & $python -I -B -X utf8 "$release\deployment\service\check_recovery.py" | Out-Host
    if($LASTEXITCODE){throw 'Isolated recovery proof failed'}
    & $python -I -B -X utf8 "$release\deployment\service\check_bingx.py" | Out-Host
    if($LASTEXITCODE){throw 'BingX offline admission proof failed'}
    & $python -I -B -X utf8 "$release\deployment\service\check_contracts.py" | Out-Host
    if($LASTEXITCODE){throw 'Shared contract proof failed'}
    return $python
}

function Set-Unit([string]$name,[string]$release,[string]$python) {
    $exe="$program\services\$(Split-Path $release -Leaf)\SyfraHost.exe"
    $image='"'+$exe+'" '+$name+' "'+$release+'" "'+$python+'" "'+$data+'"'
    $svc=Get-CimInstance Win32_Service -Filter "Name='$name'"
    if(!$svc) {
        $argsCreate=@{Name=$name;DisplayName=$name;PathName=$image;ServiceType=[byte]16;ErrorControl=[byte]1
            StartMode='Automatic';DesktopInteract=$false;StartName="NT SERVICE\$name"}
        $result=Invoke-CimMethod -ClassName Win32_Service -MethodName Create -Arguments $argsCreate
    } else {
        Assert-Unit $svc
        $result=Invoke-CimMethod -InputObject $svc -MethodName Change -Arguments @{PathName=$image;StartMode='Automatic'}
    }
    if($result.ReturnValue -ne 0){throw "SCM $name returned $($result.ReturnValue)"}
    & sc.exe failure $name reset= 86400 actions= restart/5000/restart/15000/restart/30000 | Out-Null
    if($LASTEXITCODE){throw 'SCM recovery setup failed'}
    & sc.exe failureflag $name 1 | Out-Null
    if($LASTEXITCODE){throw 'SCM failure flag failed'}
}

function Initialize-Access {
    $roles=@('NT SERVICE\SyfraWindowsTerminal','NT SERVICE\SyfraSupervisor')
    foreach($role in $roles) {
        & icacls.exe $data /grant ($role+':(OI)(CI)RX') | Out-Null
        if($LASTEXITCODE){throw 'Service access failed'}
    }
    foreach($dir in 'state','profile','temp','logs','exchange') {
        [void][IO.Directory]::CreateDirectory("$data\$dir")
        foreach($role in $roles) {
            & icacls.exe "$data\$dir" /grant ($role+':(OI)(CI)M') | Out-Null
            if($LASTEXITCODE){throw 'State ACL failed'}
        }
    }
    foreach($dir in 'profile\AppData\Local','profile\AppData\Roaming','profile\AlgoMaker','config','operator'){
        [void][IO.Directory]::CreateDirectory("$data\$dir")
    }
    & icacls.exe "$data\operator" /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
    if($LASTEXITCODE){throw 'Operator ACL failed'}
    if($next.bingx){
        foreach($name in 'exchange','broker'){
            $dir="$data\$name"
            [void][IO.Directory]::CreateDirectory($dir)
            if((Get-Item $dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Unexpected service directory'}
        }
        & icacls.exe "$data\broker" /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' 'NT SERVICE\SyfraSupervisor:(OI)(CI)M' | Out-Null
        if($LASTEXITCODE){throw 'Broker vault ACL failure'}
        if(!(Test-Path "$data\operator\execution.dpapi")){
            Add-Type -AssemblyName System.Security
            $random=New-Object byte[] 32
            [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($random)
            $plain=[Convert]::ToBase64String($random)
            $cipher=[Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::ASCII.GetBytes($plain),$null,'LocalMachine')
            [IO.File]::WriteAllText("$data\config\execution.sha256",(Get-TextHash $plain))
            [IO.File]::WriteAllBytes("$data\operator\execution.dpapi",$cipher)
            $plain=$null
        }
        if(!(Test-Path "$data\config\execution.sha256")){throw 'Missing execution verifier'}
    }
    if(!(Test-Path "$data\config\limits.txt")){
        [IO.File]::WriteAllLines("$data\config\limits.txt",[string[]]@('1','4','32','12'))
    }
    if(!(Test-Path "$data\operator\password.dpapi")){
        $bytes=New-Object byte[] 24
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $password=[Convert]::ToBase64String($bytes)
        Add-Type -AssemblyName System.Security
        $blob=[Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::ASCII.GetBytes($password),$null,'LocalMachine')
        [IO.File]::WriteAllBytes("$data\operator\password.dpapi",$blob)
        $auth='Basic '+[Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes('syfra:'+$password))
        [IO.File]::WriteAllText("$data\config\operator.sha256",(Get-TextHash $auth))
    }
}
