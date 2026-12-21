#requires -Version 5.1
[CmdletBinding(DefaultParameterSetName='Terminal')]
param(
    [switch]$AsJson,
    [Parameter(Mandatory,ParameterSetName='Monitor')]
    [ValidatePattern('^(paper|(bybit/(mainnet|testnet)|bingx/(mainnet|vst))/[A-Za-z0-9_-]{1,64})$')]
    [string]$MonitorScope,
    [Parameter(Mandatory,ParameterSetName='Monitor')][string]$StateDirectory,
    [Parameter(Mandatory,ParameterSetName='Monitor')][string]$PythonPath
)
. (Join-Path $PSScriptRoot 'scripts\Common.ps1')
Assert-SyfraPlatform
$config = Get-SyfraConfig
$service = Get-SyfraScm
$state = if ($service) { $service.State } else { 'Missing' }
$status = [ordered]@{
    Version = $config.version
    Mode = $config.mode
    TerminalService = $state
    TerminalHealthy = Test-SyfraTerminal ([int]$config.port)
    TerminalURL = "http://127.0.0.1:$($config.port)/"
    MarketDataVenue = 'Bybit Linear'
    ExecutionVenue = $config.executionVenue
    RequiredEngine = @('0.0.219','0.0.223')
    RunningEngineVersion = $null
    Campaign = $null
    ConfiguredFactoryWorkers = $config.factoryWorkers
    ActiveFactoryWorkers = 0
    LastProcessedCandleUtc = $null
    AccountExecutor = $null
    LastReconciliationUtc = $null
    BlockReason = 'Observation terminal. Use the scoped Monitor session for campaign status.'
}
if ($PSCmdlet.ParameterSetName -eq 'Monitor') {
    $python = (Get-Item -LiteralPath $PythonPath).FullName
    if ([IO.Path]::GetFileName($python) -ine 'python.exe') { throw 'Expected python.exe from the native runtime venv.' }
    $stateDir = (Get-Item -LiteralPath $StateDirectory).FullName
    Assert-NoReparsePoint $stateDir
    $controller = Join-Path $config.release 'engine\monitor_control.py'
    $result = & $python -I -B $controller --state-dir $stateDir --scope $MonitorScope status
    if ($LASTEXITCODE -ne 0) { throw 'Unable to read native Monitor state.' }
    $reply = $result | ConvertFrom-Json
    if ($reply.status -ne 200) { throw ([string]$reply.body.error) }
    $status['MonitorScope'] = $MonitorScope
    $status['Campaign'] = $reply.body.campaignId
    $status['MonitorControl'] = $reply.body
    $status['BlockReason'] = if ($reply.body.monitorControlSupported) { $null }
        elseif (-not $reply.body.available) { $reply.body.error }
        else { 'Waiting for the selected campaign and compatible local workers.' }
}
if ($AsJson) { $status | ConvertTo-Json -Depth 10 } else { [pscustomobject]$status }
