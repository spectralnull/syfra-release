#requires -RunAsAdministrator
# Optional provisioner. Use the two signed siblings from one pinned Windows x64 package.
param([string]$Source="$env:APPDATA\npm\node_modules\@openai\codex\node_modules\@openai\codex-win32-x64\vendor\x86_64-pc-windows-msvc\bin\codex.exe")
$ErrorActionPreference='Stop'
$dir='C:\Program Files\Syfra\tools'
$pins=[ordered]@{
    'codex-code-mode-host.exe'='47B2245AAA9355E89BD28C80D26B0039B5B34A5631385FECFF5ABA0CB6100AF2'
    'codex.exe'='6EEC5FE53D543A96E588E4C21810824B31154770DEA9DAC1AD2C1D9C8A177C42'
}
if(!(Test-Path 'C:\Program Files\Syfra\syfra-windows.v1')){throw 'Missing installation'}
[void][IO.Directory]::CreateDirectory($dir)
if((Get-Item $dir).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Unmanaged tool directory'}
function Assert-CodexBinary([string]$File,[string]$Expected) {
    if((Get-Item -LiteralPath $File).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Unmanaged binary'}
    if((Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -ne $Expected){throw 'Unexpected Codex version'}
    $sig=Get-AuthenticodeSignature -LiteralPath $File
    if($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch '^CN="OpenAI OpCo, LLC",'){
        throw 'Unexpected Codex publisher'
    }
}
# Validate both files before publishing either. Repair a CLI-only install without replacing the CLI.
$pending=[ordered]@{}
try {
    foreach($name in $pins.Keys){
        $dest=Join-Path $dir $name
        $path=$dest
        if(!(Test-Path -LiteralPath $dest)){
            $from=if($name -eq 'codex.exe'){$Source}else{Join-Path (Split-Path -Parent $Source) $name}
            if(!(Test-Path -LiteralPath $from -PathType Leaf)){throw "Missing signed Codex component: $name"}
            $path=Join-Path $dir "$([guid]::NewGuid()).exe"
            [IO.File]::Copy($from,$path)
            $pending[$dest]=$path
        }
        Assert-CodexBinary $path $pins[$name]
    }
    foreach($dest in $pending.Keys){[IO.File]::Move($pending[$dest],$dest)}
    & "$dir\codex.exe" --version
    if($LASTEXITCODE){throw 'Codex version check failed'}
    Write-Output 'Codex CLI and Code Mode host signed and verified'
}finally{
    foreach($path in $pending.Values){
        if(Test-Path -LiteralPath $path){[IO.File]::Delete($path)}
    }
}
