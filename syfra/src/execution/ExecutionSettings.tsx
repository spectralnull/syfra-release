import { useState, type FormEvent } from 'react'
import type { ExecutionFeed, ExecutionView } from './useExecution'
import type { BingxEnvironment } from './contracts'
import { BingxCoverage } from './BingxCoverage'
import { BybitAccountForm, UpdateBybitCredentials } from './BybitAccountForm'

import { CampaignAuthorization } from './CampaignAuthorization'
import { EntryRecovery } from './EntryRecovery'
import { AllocationSettings } from './AllocationSettings'
import { accountErrorMessage, accountName, entryHoldMessage, fundingNotice, utcTime, venueName } from './presentation'

const choices = { paper: 'Paper', bybit: 'Live · Bybit', bingx: 'Live · BingX' } as const
function PaperSettings({ execution: e }: { execution: ExecutionFeed }) {
  const published = e.status?.paper
  const [choice, setChoice] = useState('')
  const wallet = published?.wallets.find((w) => w.id === (choice || published.activeWalletId))
  const disabled = !published || e.busy || Boolean(e.readError)
  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const fields = new FormData(form)
    const walletId = String(fields.get('name')).trim()
    void e
      .submit({
        action: 'paper-create',
        walletId,
        initialCapitalUsdt: String(fields.get('capital')).trim(),
      })
      .then((ok) => {
        if (ok) {
          form.reset()
          setChoice(walletId)
        }
      })
  }
  return (
    <>
      {Boolean(published?.wallets.length) && (
        <section className="exec-section">
          <label>
            Paper wallet
            <select
              aria-label="Paper wallet"
              value={choice || published?.activeWalletId || ''}
              onChange={(ev) => setChoice(ev.target.value)}
            >
              {published?.wallets.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.id}
                  {w.id === published.activeWalletId ? ' · active' : ''}
                </option>
              ))}
            </select>
          </label>
          {wallet && (
            <dl className="settings-metrics paper-metrics">
              <div>
                <dt>Initial capital</dt>
                <dd>{wallet.initialCapitalUsdt} USDT</dd>
              </div>
              <div>
                <dt>Ledger cash</dt>
                <dd>{wallet.cashUsdt} USDT</dd>
              </div>
              <div>
                <dt>Open positions</dt>
                <dd>{wallet.positions}</dd>
              </div>
            </dl>
          )}
          <button
            className="st-action"
            disabled={disabled || !wallet || wallet.id === published?.activeWalletId}
            onClick={() => wallet && void e.submit({ action: 'paper-resume', walletId: wallet.id })}
          >
            Resume recorded wallet
          </button>
        </section>
      )}
      <form onSubmit={create} className="exec-section">
        <h3>Create paper wallet</h3>
        <label>
          Wallet ID
          <input
            required
            name="name"
            maxLength={40}
            pattern="[a-z0-9][a-z0-9_\-]{0,39}"
            autoComplete="off"
            placeholder="swing-paper"
          />
        </label>
        <label>
          Initial wallet capital · USDT
          <input
            required
            name="capital"
            type="number"
            min=".00000001"
            step=".00000001"
            max="999999999999.99999999"
            placeholder="1000"
          />
        </label>
        <p>
          The Monitor uses this wallet on its next cycle. Each Factory backtest keeps its own
          capital.
        </p>
        <button disabled={disabled} className="st-action st-action-accent">
          Create and select wallet
        </button>
      </form>
      {e.status?.paperError && <p className="account-message error">{e.status.paperError}</p>}
    </>
  )
}

interface SettingsProps {
  execution: ExecutionFeed
  onResearch: () => void
}

function LiveSettings({ execution: e, onResearch }: SettingsProps) {
  const a = e.account
  const [catalogEnvironment, setCatalogEnvironment] = useState<BingxEnvironment>('mainnet')
  const environment = a ? (a.environment === 'vst' ? 'vst' : 'mainnet') : catalogEnvironment
  return (
    <>
      {e.accounts.length > 0 ? (
        <label>
          Execution account
          <select
            aria-label="Execution account"
            value={a?.id ?? ''}
            onChange={(ev) => e.select(e.view.venue, ev.target.value)}
          >
            {!a && <option value="">Choose an account</option>}
            {e.accounts.map((account) => (
              <option key={account.id} value={account.id}>
                {accountName(account)} · {account.environment} ·{' '}
                {account.observing ? 'watching signals' : account.mode}
              </option>
            ))}
          </select>
        </label>
      ) : e.view.venue === 'bybit' ? (
        e.status?.live && <BybitAccountForm execution={e} />
      ) : (
        <p className="account-message">
          Register an account alias and its credential references in the execution host’s
          accounts.json to connect here.
        </p>
      )}
      {e.view.venue === 'bingx' && !a && (
        <label>
          Catalog environment
          <select
            value={catalogEnvironment}
            onChange={(event) => setCatalogEnvironment(event.target.value as BingxEnvironment)}
          >
            <option value="mainnet">BingX mainnet</option>
            <option value="vst">BingX VST</option>
          </select>
        </label>
      )}
      {a && (
        <>
          <dl className="settings-metrics">
            <div>
              <dt>Exchange equity</dt>
              <dd>
                {a.equity ?? '—'} <small>USDT</small>
              </dd>
            </div>
            <div>
              <dt>Available</dt>
              <dd>
                {a.available ?? '—'} <small>USDT</small>
              </dd>
            </div>
          </dl>
          <dl className="account-balance">
            <div>
              <dt>Account reference</dt>
              <dd>{a.accountTag ?? a.id}</dd>
            </div>
            <div>
              <dt>Connection</dt>
              <dd className="settings-connection" data-connected={a.connected}>
                {a.connected ? 'Connected' : 'Disconnected'}
              </dd>
            </div>
            {a.venue === 'bybit' && typeof a.bybitCanTrade === 'boolean' && (
              <div>
                <dt>Permissão da chave</dt>
                <dd>{a.bybitCanTrade ? 'Ordens de derivativos habilitadas' : 'Sem permissão para ordens de derivativos'}</dd>
              </div>
            )}
            <div>
              <dt>Admission</dt>
              <dd>{a.observing ? 'Observing signals' : a.mode}</dd>
            </div>
            <div>
              <dt>Last account read</dt>
              <dd>{utcTime(a.positionSnapshotMs ?? a.lastReconciledMs)}</dd>
            </div>
            <div>
              <dt>Last reconciliation</dt>
              <dd>{utcTime(a.lastReconciledMs)}</dd>
            </div>
          </dl>
          {a.mode === 'observe' && (
            <button
              className="st-action"
              disabled={Boolean(e.busy || e.readError)}
              onClick={() => void e.submit({ action: 'connect', accountId: a.id })}
            >
              {a.connected ? 'Refresh account preflight' : 'Connect and check account'}
            </button>
          )}
          {a.venue === 'bybit' && a.environment === 'mainnet' && a.mode === 'observe' && e.accounts.length === 1 && (
            <UpdateBybitCredentials key={a.id} execution={e} />
          )}
          {(a.entryHold || a.error) && (
            <p className="account-message error" role="status">
              {entryHoldMessage(a) || accountErrorMessage(a)}
            </p>
          )}
          {fundingNotice(a) && <p className="account-message" role="status">{fundingNotice(a)}</p>}
          <EntryRecovery execution={e} />
          {a.connected && <AllocationSettings
            key={[a.id, a.accountTag, a.allocation?.manualUsdt, a.allocation?.monitorUsdt].join(':')}
            account={a} execution={e} />}
          {(a.connected || a.observing || a.mode !== 'observe') && (
            <CampaignAuthorization account={a} execution={e} onResearch={onResearch} key={a.id} />
          )}
        </>
      )}
      {e.status?.liveError && <p className="account-message error">{e.status.liveError}</p>}
      {e.view.venue === 'bingx' && (
        <BingxCoverage
          key={environment}
          environment={environment}
          catalog={e.status?.live?.catalogs?.[environment]}
          readError={e.readError || e.status?.liveError}
          disabled={Boolean(e.busy || e.readError || e.status?.liveError || !e.status?.live)}
          onRefresh={() => e.submit({ action: 'refresh-catalog', environment })}
        />
      )}
    </>
  )
}

export function ExecutionSettings({ execution: e, onResearch }: SettingsProps) {
  return (
    <div className="account-settings execution-settings">
      <header className="execution-heading">
        <h2>Execution</h2>
        <p className="execution-source">Signal · {e.view.venue === 'paper' ? 'Fonte da campanha' : 'Bybit Linear'} / AlgoMaker + QuantInsight</p>
      </header>
      <div className="exec-modes" role="group" aria-label="Execution view">
        {(Object.entries(choices) as [ExecutionView['venue'], string][]).map(([v, label]) => (
          <button
            className="st-action"
            key={v}
            aria-pressed={e.view.venue === v}
            disabled={e.busy}
            onClick={() => e.select(v)}
          >
            {label}
          </button>
        ))}
      </div>
      {e.activeAccounts.length > 0 && (
        <details className="active-execution">
          <summary>
            Accounts managing live orders <strong>{e.activeAccounts.length}</strong>
          </summary>
          <div className="settings-account-list">
            {e.activeAccounts.map((account) => (
              <button
                key={account.id}
                type="button"
                className="st-action"
                disabled={e.busy}
                onClick={() => e.select(account.venue, account.id)}
              >
                <span>{account.alias}</span>
                <small>{venueName(account.venue)} · {account.environment} · {account.mode}</small>
              </button>
            ))}
          </div>
        </details>
      )}
      {!e.status && !e.readError && (
        <p className="account-message" role="status">
          Reading execution state…
        </p>
      )}
      {e.view.venue === 'paper' ? (
        <PaperSettings execution={e} />
      ) : (
        <LiveSettings execution={e} onResearch={onResearch} />
      )}
    </div>
  )
}
