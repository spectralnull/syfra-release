#requires -Version 5.1
#requires -RunAsAdministrator
param([switch]$Device)
$ErrorActionPreference='Stop'
$data='C:\ProgramData\Syfra'
$exe='C:\Program Files\Syfra\tools\codex.exe'
$stage="$data\operator\login-$([guid]::NewGuid().ToString('N'))"
$mode='chatgpt-'+[guid]::NewGuid().ToString('N')
$store="$data\codex-sessions"
$entry="$store\$mode"
$marker="$data\config\codex.configured"
$lock=$null
$raw=$null
$done=$false
$cleanupFailed=$false
try {
    if(!(Test-Path "$data\syfra-windows.v1") -or !(Test-Path "$data\operator")){throw 'Missing Syfra installation'}
    $lock=[IO.File]::Open("$data\operator\codex-login.lock",'OpenOrCreate','ReadWrite','None')
    if((Get-FileHash $exe).Hash -ne '6EEC5FE53D543A96E588E4C21810824B31154770DEA9DAC1AD2C1D9C8A177C42'){throw 'Unexpected Codex CLI'}
    [void][IO.Directory]::CreateDirectory($stage)
    # Only this process inherits the temporary profile. Never use a personal Codex login.
    foreach($name in @('OPENAI_API_KEY','OPENAI_BASE_URL','CODEX_API_KEY','CODEX_AUTH_FILE','CODEX_ACCESS_TOKEN','CODEX_CONFIG','SYFRA_RESEARCH_CODEX_API_KEY')){
        [Environment]::SetEnvironmentVariable($name,$null,'Process')
    }
    $env:CODEX_HOME=$stage
    Set-Location $stage
    $options=@('--no-daemon','-c','cli_auth_credentials_store=file','-c','forced_login_method=chatgpt','login')
    Write-Host 'Conecte o ChatGPT ao Syfra. Conclua o login no navegador desta sessao RDP.'
    if($Device){ & $exe @options --device-auth }else{ & $exe @options }
    if($LASTEXITCODE -or !(Test-Path "$stage\auth.json")){throw 'Incomplete login'}
    & $exe @options status
    if($LASTEXITCODE){throw 'Invalid login'}
    $raw=[IO.File]::ReadAllBytes("$stage\auth.json")
    $session=[Text.Encoding]::UTF8.GetString($raw) | ConvertFrom-Json
    if($session.auth_mode -ne 'chatgpt' -or $session.OPENAI_API_KEY -or
       !$session.tokens.access_token -or !$session.tokens.refresh_token){throw 'Expected ChatGPT login'}
    Add-Type -AssemblyName System.Security
    $protected=[Security.Cryptography.ProtectedData]::Protect($raw,$null,'LocalMachine')
    [void][IO.Directory]::CreateDirectory($store)
    if((Get-Item $store).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Unsafe directory'}
    & icacls.exe $store /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' 'NT SERVICE\SyfraSupervisor:(OI)(CI)RX' | Out-Null
    if($LASTEXITCODE){throw 'Session ACL failed'}
    [void][IO.Directory]::CreateDirectory($entry)
    [IO.File]::WriteAllBytes("$entry\session.dpapi",$protected)
    & icacls.exe $entry /grant:r 'NT SERVICE\SyfraSupervisor:(OI)(CI)M' | Out-Null
    if($LASTEXITCODE){throw 'Session ACL failed'}
    $tmp="$marker.$mode.tmp"
    [IO.File]::WriteAllText($tmp,$mode,[Text.Encoding]::ASCII)
    if(Test-Path $marker){[IO.File]::Replace($tmp,$marker,"$stage\old-marker")}else{[IO.File]::Move($tmp,$marker)}
    $done=$true
}catch{
    Write-Host 'Nao foi possivel completar o login. Nenhuma nova sessao foi ativada.' -ForegroundColor Yellow
}finally{
    if($raw){[Array]::Clear($raw,0,$raw.Length)}
    $session=$null
    Set-Location $data
    if(Test-Path $stage){
        try{[IO.Directory]::Delete($stage,$true)}
        catch{$cleanupFailed=$true}
    }
    if($lock){$lock.Dispose()}
}
if($cleanupFailed){
    Write-Host "Nao foi possivel apagar o perfil temporario. Remova apenas a pasta $stage apos fechar o Codex." -ForegroundColor Yellow
    [void](Read-Host 'Pressione Enter para continuar')
}
if($done){
    Write-Host 'Login do Syfra salvo. Reabra Settings ou atualize o painel com Ctrl+F5.' -ForegroundColor Green
    Start-Sleep 5
}else{
    Write-Host 'Se o navegador nao retornar ao Codex, use o atalho Conectar Codex por codigo.'
    [void](Read-Host 'Pressione Enter para fechar')
    exit 1
}
