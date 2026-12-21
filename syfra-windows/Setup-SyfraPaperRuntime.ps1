#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$QuantInsightDirectory,
    [Parameter(Mandatory)][string]$Destination
)
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
$stage = 2
try {
    Assert-SyfraPlatform
    $source = Get-Item -LiteralPath $QuantInsightDirectory
    if (-not $source.PSIsContainer) { throw 'Select the authorized QuantInsight checkout.' }
    if (-not [IO.Path]::IsPathRooted($Destination) -or $Destination -notmatch '^[A-Za-z]:[\\/]') {
        throw 'Choose a new directory on a local drive.'
    }
    $dest = [IO.Path]::GetFullPath($Destination)
    Assert-NoReparsePoint $dest
    if (Test-Path -LiteralPath $dest) { throw 'The destination already exists. Choose a new directory.' }
    $git = (Get-Command git.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $py = (Get-Command py.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    & $py -3.11 -I -c 'import platform, struct, sys; sys.exit(not (platform.machine().lower() in (''amd64'', ''x86_64'') and struct.calcsize(''P'') == 8))'
    if ($LASTEXITCODE -ne 0) { throw 'Install CPython 3.11 x64 with the Python launcher.' }

    $reference = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'engine\fixtures\linux-reference.json') -Raw | ConvertFrom-Json
    $revision = $reference.source.quantInsightCommit
    $stage = 3
    # Archive the pinned sources from the supplied checkout. Local changes, untracked
    # files, credentials, .git hooks and history are never copied into the venv.
    & $git -C $source.FullName cat-file -e ($revision + '^{commit}')
    if ($LASTEXITCODE -ne 0) { throw 'The QuantInsight checkout lacks the required revision.' }
    New-Item -ItemType Directory -Path $dest -ErrorAction Stop | Out-Null
    $archive = Join-Path $dest 'quantinsight-source.zip'
    & $git -C $source.FullName archive --format=zip "--output=$archive" $revision -- pyproject.toml README.md src/quantinsight
    if ($LASTEXITCODE -ne 0) { throw 'Could not export the QuantInsight package.' }
    $qi = Join-Path $dest 'quantinsight'
    Expand-Archive -LiteralPath $archive -DestinationPath $qi -ErrorAction Stop
    $sweepPatch = Join-Path $PSScriptRoot 'tools\patches\quantinsight-sweep-2h.patch'
    if ((Get-FileHash -LiteralPath $sweepPatch -Algorithm SHA256).Hash -ine $reference.source.quantInsightSweepPatchSha256) {
        throw 'The QuantInsight 2h patch differs from the release manifest.'
    }
    $previousCeiling = $env:GIT_CEILING_DIRECTORIES
    try {
        $env:GIT_CEILING_DIRECTORIES = $dest
        & $git -C $qi -c core.autocrlf=false apply --whitespace=error $sweepPatch
        if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the QuantInsight 2h module for this runtime.' }
    } finally {
        $env:GIT_CEILING_DIRECTORIES = $previousCeiling
    }

    $stage = 4
    $name = 'mm_engine-0.0.223-cp311-cp311-win_amd64.whl'
    $expected = 'e31e5b24209fea7732b0f9ccc824ffb0b77e6ac8582ddd06a391415f121614df'
    $wheel = Join-Path $dest $name
    Write-Host "Downloading AlgoMaker 0.0.223 from the supplier..."
    Invoke-WebRequest -UseBasicParsing -Uri ("https://algomakers.com/claude/" + $name) -OutFile $wheel -TimeoutSec 180
    if ((Get-FileHash -LiteralPath $wheel -Algorithm SHA256).Hash -ine $expected) {
        throw 'Downloaded wheel does not match the published SHA-256.'
    }

    $stage = 5
    $venv = Join-Path $dest 'venv'
    & $py -3.11 -I -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'CPython could not create the virtual environment.' }
    $python = Join-Path $venv 'Scripts\python.exe'
    & $python -I -m pip --isolated --disable-pip-version-check install --no-input --index-url https://pypi.org/simple "numpy==$($reference.source.numpy)" "pandas==$($reference.source.pandas)" $wheel $qi
    if ($LASTEXITCODE -ne 0) { throw 'Package installation failed. Review the installer output.' }
    $stage = 6
    & $python -I -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'Incomplete dependencies in the new runtime.' }
    & $python -I -B (Join-Path $PSScriptRoot 'engine\probe.py') --wheel $wheel --sha256 $expected --check-wheel
    if ($LASTEXITCODE -ne 0) { throw 'The installed wheel failed verification.' }
    Write-Host 'Runtime prepared. Configure the license, then validate the engine in /pesquisa.'
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit $stage
}
