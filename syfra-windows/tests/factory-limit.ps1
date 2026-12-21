# Parse both scripts and run the idle guard against fixtures. Never control services.
$ErrorActionPreference='Stop'
foreach ($entry in 'Test-FactoryMcp', 'Set-FactoryLimit') {
    $path=Join-Path $PSScriptRoot "../scripts/$entry.ps1"
    $issues=$null
    $tree=[System.Management.Automation.Language.Parser]::ParseFile($path,[ref]$null,[ref]$issues)
    if($issues.Count){throw $issues[0]}
}
$fn=$tree.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Assert-IdlePanel'},$false)
if(!$fn){throw 'Missing idle check'}
. ([scriptblock]::Create($fn.Extent.Text))
$now=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
$power=@{on=$true;jobs=0;targets=@{factory=0;monitor=0;execution=1}}
$control=@{available=$true}
$account=@{mode='observe';connected=$true;lastReconciledMs=$now;positions=@();orders=@();unattributedOpenOrders=@();manualTickets=@()}
$wallet=@{paper=@{wallets=@()};live=@{workerHeartbeatMs=$now;windowsBingx=$true;accounts=@($account)}}
Assert-IdlePanel $power $wallet $control
$checked=0
foreach ($case in @(
    { $power.targets.factory=1 }, { $power.targets.monitor=1 }, { $power.jobs=1 },
    { $account.mode='live' }, { $account.authorizedPolicyRef='test' }, { $account.campaignId='test' },
    { $account.positions=@('test') }, { $account.orders=@('test') }, { $account.manualTickets=@('test') },
    { $account.unattributedOpenOrders=@('test') }, { $account.lastReconciledMs=$now-31000 },
    { $account.connected=$false }, { $wallet.live.workerHeartbeatMs=$now-16000 },
    { $wallet.live.accounts=$null }, { $wallet.paper.wallets=@(@{positions=0;pendingEntries=1}) }
)){
    & {
        $power=$power.Clone()
        $power.targets=$power.targets.Clone()
        $account=$account.Clone()
        $wallet=@{paper=$wallet.paper.Clone();live=$wallet.live.Clone()}
        $wallet.live.accounts=@($account)
        & $case
        try {Assert-IdlePanel $power $wallet $control} catch {
            if($_.Exception.Message -notmatch '^(Service busy|Paper exposure|Account active)'){throw}
            return
        }
        throw "Unprotected case $case"
    }
    $checked++
}
Assert-IdlePanel $power $wallet $control
Write-Output "Passed idle check and $checked negative cases"
