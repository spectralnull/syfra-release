# Exercise the installer in a temp directory. Stub signature, pinned hashes and version invocation only.
$ErrorActionPreference='Stop'
$windows=Join-Path $PSScriptRoot '../windows'
foreach($name in 'install-staged','install-codex'){
    $file=(Resolve-Path "$windows/$name.ps1").Path
    $issues=$null
    $null=[System.Management.Automation.Language.Parser]::ParseFile($file,[ref]$null,[ref]$issues)
    if($issues){throw $issues[0]}
}
$raw=Get-Content -LiteralPath $file -Raw
$root=Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N'))
$src=Join-Path $root 'vendor'
$tools=Join-Path $root 'tools'
$cli=Join-Path $src 'codex.exe'
$helper=Join-Path $src 'codex-code-mode-host.exe'
$installedCli=Join-Path $tools 'codex.exe'
$installedHost=Join-Path $tools 'codex-code-mode-host.exe'
function Get-AuthenticodeSignature($LiteralPath) {
    $publisher=if($badPublisher -and ((Get-Content $LiteralPath -Raw) -eq 'host')){'CN=Wrong'}else{'CN="OpenAI OpCo, LLC", C=US'}
    [pscustomobject]@{ Status='Valid'; SignerCertificate=@{Subject=$publisher} }
}
function Assert-Rejected($expected) {
    try { & $installer -Source $cli | Out-Null }
    catch { if($_.Exception.Message -like $expected){return}; throw }
    throw "Expected rejection $expected"
}
try{
    [void][IO.Directory]::CreateDirectory($src)
    [IO.File]::WriteAllText($cli,'cli')
    [IO.File]::WriteAllText($helper,'host')
    [IO.File]::WriteAllText((Join-Path $root 'syfra-windows.v1'),'')
    $raw=$raw.Replace('#requires -RunAsAdministrator','').Replace('C:\Program Files\Syfra\tools',$tools)
    $raw=$raw.Replace('C:\Program Files\Syfra\syfra-windows.v1',(Join-Path $root 'syfra-windows.v1'))
    $raw=$raw.Replace('6EEC5FE53D543A96E588E4C21810824B31154770DEA9DAC1AD2C1D9C8A177C42',(Get-FileHash $cli).Hash)
    $raw=$raw.Replace('47B2245AAA9355E89BD28C80D26B0039B5B34A5631385FECFF5ABA0CB6100AF2',(Get-FileHash $helper).Hash)
    $raw=$raw.Replace('& "$dir\codex.exe" --version','$LASTEXITCODE=0')
    $installer=[scriptblock]::Create($raw)
    $badPublisher=$true
    Assert-Rejected 'Unexpected Codex publisher'
    $badPublisher=$false
    [IO.File]::WriteAllText($cli,'invalid')
    Assert-Rejected 'Unexpected Codex version'
    if(@(Get-ChildItem $tools).Count){throw 'Published or left a partial installation'}
    [IO.File]::WriteAllText($cli,'cli')
    & $installer -Source $cli | Out-Null
    if(!(Test-Path $installedHost) -or !(Test-Path $installedCli)){throw 'Incomplete pair'}
    $stamp=(Get-Item $installedCli).LastWriteTimeUtc
    [IO.File]::Delete($installedHost)
    [IO.File]::Delete($helper)
    Assert-Rejected 'Missing signed Codex component*'
    [IO.File]::WriteAllText($helper,'host')
    & $installer -Source $cli | Out-Null
    [IO.File]::Delete($helper)
    & $installer -Source $cli | Out-Null
    if((Get-Content $installedHost -Raw) -ne 'host' -or (Get-Item $installedCli).LastWriteTimeUtc -ne $stamp){throw 'Repair failed'}
    [IO.File]::WriteAllText($installedHost,'tampered')
    Assert-Rejected 'Unexpected Codex version'
    Write-Output 'PASS clean install, missing host, repair, repeat, invalid publisher, source and installed hash'
}finally{
    if(Test-Path -LiteralPath $root){[IO.Directory]::Delete($root,$true)}
}
