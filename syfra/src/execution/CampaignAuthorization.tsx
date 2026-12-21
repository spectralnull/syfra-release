import { useState } from 'react'
import { campaignFunds } from './allocation'
import { campaignAuthorization, campaignEntryChoice, monitorEntryMode, type EntryPreference, type ResearchBinding } from './authorization'
import type { ExecutionFeed } from './useExecution'
import type { CampaignPolicy, LiveAccount, LivePolicy } from './contracts'
import { accountName, contractScope, leverageLabel, venueName } from './presentation'
import { describeBingxProtection, describeLeg, type MonitorExecution } from '../strategies/control/monitorMethods'

const monitorEntryLabels = { limit_gtc: 'Limite GTC', fok: 'Limite FOK', ioc: 'Limite IOC', market: 'A mercado', passive_gtc_chase: 'GTC passiva + Chase' }

function PolicySummary({
  policy,
  venue,
  bingxSpreadWarningBps,
  campaignId,
  proposal,
  preview,
  fromAlgoMaker,
  monitorExecution,
  collapsible = false,
}: {
  policy: LivePolicy
  venue: LiveAccount['venue']
  bingxSpreadWarningBps?: string | null
  campaignId: string | null | undefined
  proposal?: boolean
  preview?: boolean
  fromAlgoMaker: boolean
  monitorExecution?: MonitorExecution
  collapsible?: boolean
}) {
  const marginPerSlot = policy.positionSizing === 'margin_per_slot'
  const fixedMargin = marginPerSlot ? policy.marginPerSlotUsdt : undefined
  const protection = monitorExecution?.protection
  const bracket = policy.exitMode === 'sweep_wick_3r'
  const marketEntry = monitorExecution ? monitorExecution.entry.mode === 'market' : monitorEntryMode(venue, policy) === 'market'
  const rows = [
    ['Campanha', campaignId || '—'],
    [marginPerSlot ? 'Margem total do Monitor' : 'Teto de exposição', policy.budgetUsdt + ' USDT'],
    fixedMargin ? ['Margem por posição', fixedMargin + ' USDT']
      : [marginPerSlot ? 'Margem máxima por vaga' : 'Máximo por ordem', policy.orderCapUsdt + ' USDT'],
    ['Posições simultâneas', policy.maxPositions],
    policy.useVenueLeverage
      ? ['Alavancagem', (venue === 'bybit' ? 'Vigente na Bybit por contrato' : 'Vigente na BingX por lado e contrato') + (policy.maxLeverage ? ' · teto de ' + policy.maxLeverage + '×' : '')]
      : [leverageLabel(policy.exactLeverage || policy.requireLeverage10x), policy.maxLeverage + '×'],
    ...(policy.authorizedEntryWindowSeconds ? [['Prazo após o fechamento', policy.authorizedEntryWindowSeconds + ' s']] : []),
    ['Contratos', contractScope(policy)],
    [preview && !monitorExecution ? 'Entrada na prévia do Monitor' : 'Entrada do Monitor',
      monitorExecution ? describeLeg(monitorExecution.entry) : monitorEntryLabels[monitorEntryMode(venue, policy)]],
    ...(protection ? [['Proteção do Monitor', describeBingxProtection(protection) + ' · stop a mercado']] :
      bracket ? [['Saída', venue === 'bingx'
      ? 'Stop no extremo do candle da Bybit · alvo a 3R do preço médio executado na BingX'
      : 'Stop no extremo do sweep · alvo a 3R do preço executado']] : []),
    ...(monitorExecution ? [[protection || bracket ? 'Execução do Take Profit' : 'Saída por tempo', describeLeg(monitorExecution.exit)]] :
      venue === 'bingx' && bracket ? [['Execução da saída',
      policy.bingxExitMode === 'gtc_chase' ? 'Stop a mercado · ao atingir o alvo, GTC com Chase contínuo' : 'Stop a mercado · alvo limite GTC fixo']] : []),
  ]
  const title = fromAlgoMaker ? 'Política de execução · AlgoMaker' : 'Política autorizada'
  const fields = (
    <>
      <dl className="account-balance">
        {rows.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {monitorExecution && <p className="account-message">Métodos configurados para as próximas entradas do Monitor.</p>}
      {venue === 'bybit' && marketEntry && (
        <p className="account-message">O Monitor envia a entrada a mercado na Bybit com a tolerância de slippage da campanha. O preço final depende das ofertas disponíveis no livro.</p>
      )}
      {venue === 'bingx' && !monitorExecution && policy.bingxEntryMode === 'limit_gtc' && (
        <p className="account-message">Preço fixo no melhor bid para compra ou ask para venda. O Monitor solicita o cancelamento do saldo ao vencer o sinal.</p>
      )}
      {venue === 'bingx' && !monitorExecution && policy.bingxEntryMode === 'fok' && (
        <p className="account-message">A BingX executa a quantidade integral imediatamente dentro do limite ou cancela a ordem inteira.</p>
      )}
      {venue === 'bingx' && !monitorExecution && policy.bingxEntryMode === 'passive_gtc_chase' && (
        <p className="account-message">Compra 0,20% abaixo do bid ou venda 0,20% acima do ask. O Chase acompanha o melhor preço do mesmo lado dentro dos limites da campanha. O executor solicita o cancelamento do saldo ao vencer o sinal.</p>
      )}
      {venue === 'bingx' && marketEntry && (
        <p className="account-message">O executor verifica a profundidade antes do envio. A BingX executa a ordem a mercado aos preços disponíveis quando ela chega ao livro.</p>
      )}
      {marginPerSlot ? (
        <p className="account-message">Cada vaga inclui a reserva para taxas. O executor usa a alavancagem vigente do lado do contrato para calcular o nocional e arredonda a quantidade para baixo conforme o lote.</p>
      ) : policy.splitPositionBudget && (
        <p className="account-message">A exposição total é dividida entre {policy.maxPositions} posições. Cada parte inclui a reserva para taxas.</p>
      )}
      {proposal && (
        <p className="account-message">
          {fixedMargin ? 'O saldo disponível do Monitor determina quantas vagas podem ser abertas com a margem completa.' : marginPerSlot
            ? 'Na autorização, o saldo disponível do Monitor pode reduzir a margem total e a margem por vaga.'
            : 'Na autorização, a parcela disponível do Monitor limita a exposição e o valor por ordem.'}
        </p>
      )}
      <details>
        <summary>Proteções de preço</summary>
        <dl className="account-balance">
          {venue === 'bingx' && policy.bingxEntrySpreadCapBps !== undefined ? (
            <div>
              <dt>Spread máximo de entrada no livro da BingX</dt>
              <dd>{policy.bingxEntrySpreadCapBps} bps</dd>
            </div>
          ) : venue === 'bingx' && bingxSpreadWarningBps !== undefined ? (
            <div>
              <dt>Spread no livro da BingX</dt>
              <dd>{bingxSpreadWarningBps === null
                ? 'Aguardando confirmação do executor'
                : 'Informativo · aviso acima de ' + bingxSpreadWarningBps + ' bps'}</dd>
            </div>
          ) : (
            <div>
              <dt>Spread máximo no livro da {venueName(venue)}</dt>
              <dd>{policy.maxSpreadBps} bps</dd>
            </div>
          )}
          {venue !== 'bingx' && (
            <div>
              <dt>Diferença máxima entre mercados</dt>
              <dd>{policy.maxBasisBps} bps</dd>
            </div>
          )}
          <div>
            <dt>{venue === 'bingx' && marketEntry ? 'Slippage na verificação do livro' : 'Slippage máximo'}</dt>
            <dd>{policy.maxSlippageBps} bps</dd>
          </div>
          <div>
            <dt>Idade máxima da cotação</dt>
            <dd>{policy.maxQuoteAgeMs} ms</dd>
          </div>
        </dl>
      </details>
    </>
  )
  return (
    <section className="exec-section campaign-policy" aria-label="Política de execução">
      {collapsible ? (
        <details className="authorized-policy">
          <summary>{title}</summary>
          {fields}
        </details>
      ) : (
        <>
          <h3>{title}</h3>
          {fields}
        </>
      )}
    </section>
  )
}

function BingxEntryFields({ options, mode, disabled, choose }: {
  options: CampaignPolicy[]; mode: EntryPreference['mode']; disabled: boolean; choose: (mode: EntryPreference['mode']) => void
}) {
  const modes = options.map(option => monitorEntryMode('bingx', option.policy))
  const type = mode === 'market' ? 'market' : 'limit'
  const validity = mode === 'passive_gtc_chase' ? 'limit_gtc' : mode
  return <fieldset className="exec-section">
    <legend>Entrada do Monitor</legend>
    <label>Order Type
      <select value={type} disabled={disabled} onChange={event =>
        choose(event.target.value === 'limit' ? 'ioc' : 'market')}>
        <option value="limit">Limit · preço limite</option>
        {modes.includes('market') && <option value="market">Market · a mercado</option>}
      </select>
    </label>
    {type === 'limit' && <label>Time in Force
      <select disabled={disabled} value={validity} onChange={event => choose(event.target.value as EntryPreference['mode'])}>
        {(['ioc', 'limit_gtc', 'fok'] as const).map(key => modes.includes(key) &&
          <option key={key} value={key}>{monitorEntryLabels[key]}</option>)}
      </select>
    </label>}
    {validity === 'limit_gtc' && modes.includes('passive_gtc_chase') && <label>Ajuste de preço
      <select disabled={disabled} value={mode}
        onChange={event => choose(event.target.value === 'passive_gtc_chase' ? 'passive_gtc_chase' : 'limit_gtc')}>
        <option value="limit_gtc">Preço fixo</option>
        <option value="passive_gtc_chase">Chase passivo</option>
      </select>
    </label>}
    {validity === 'limit_gtc' && <small>O Monitor cancela o saldo da entrada conforme o prazo do sinal.</small>}
  </fieldset>
}

interface AuthorizationProps {
  account: LiveAccount
  execution: ExecutionFeed
  research?: ResearchBinding
  onResearch?: () => void
  controllerHold?: string
}

export function CampaignAuthorization({
  account,
  execution: e,
  research,
  onResearch,
  controllerHold,
}: AuthorizationProps) {
  const { proposal: published, review, ready, reason } = campaignAuthorization(account, e, research)
  const [preference, setPreference] = useState<EntryPreference | null>(null)
  const { base, scope, mode, alternatives, selected, signed, marketSupported, hasSupportedAlternatives } =
    campaignEntryChoice(account, published, review, preference)
  const proposal = selected ?? base
  const canAuthorize = ready && !controllerHold && !!signed
  const reviewing = account.mode === 'observe' && account.connected && campaignFunds(account) &&
    Boolean(published || review)
  const live = account.mode === 'live'
  const draining = account.mode === 'draining'
  const viewingSubscription = live || draining
  const currentPolicy = published ?? review
  const liveMethods = live && account.researchRequestId && currentPolicy && currentPolicy.campaignId === account.campaignId &&
    currentPolicy.researchRequestId === account.researchRequestId ? currentPolicy.monitorExecution : undefined
  const canStop = !research && (live || account.observing)
  const target = accountName(account) + ' · ' + venueName(account.venue) + ' ' + account.environment

  let status = ''
  if (draining) status = 'Novas entradas suspensas. O executor gerencia as saídas pendentes.'
  else if (live && !campaignFunds(account)) {
    status = 'Autorização existente. Para novas entradas, defina uma parcela positiva para o Monitor em Settings.'
  } else if (live) {
    status = research
      ? account.researchRequestId === research.requestId &&
        account.campaignId === research.campaignId
        ? 'Execução live autorizada para esta campanha.'
        : 'A conta tem autorização para outra campanha.'
      : 'Execução live autorizada.'
  } else status = reason || controllerHold || (published && !signed
    ? 'O modo escolhido aguarda suporte do executor. Selecione outro modo para autorizar agora.' : '')

  function observe() {
    if (canAuthorize && signed && !e.busy)
      void e.submit({ action: 'watch', accountId: account.id, policyRef: signed.policyRef })
  }
  return (
    <>
      {viewingSubscription && account.policy && (
        <PolicySummary
          policy={account.policy}
          venue={account.venue}
          bingxSpreadWarningBps={account.bingxSpreadWarningBps}
          campaignId={account.campaignId}
          fromAlgoMaker={Boolean(account.authorizedPolicyRef)}
          monitorExecution={liveMethods}
          collapsible={!research}
        />
      )}
      {!viewingSubscription && proposal && (
        <>
          {base && alternatives.some(option => option.policy.bingxEntryMode === 'fok') ? <BingxEntryFields
            options={[base, ...alternatives]} mode={mode} disabled={e.busy}
            choose={next => setPreference({ scope, mode: next })} />
          : base && (alternatives.length > 0 || !selected) && <label>Modo de entrada do Monitor
            <select aria-label="Modo de entrada do Monitor" value={selected?.policyRef ?? ''} disabled={e.busy}
              onChange={(event) => {
                const option = [base, ...alternatives].find(choice => choice.policyRef === event.target.value)
                if (option) setPreference({ scope, mode: monitorEntryMode(account.venue, option.policy) })
              }}>
              {!selected && <option value="" disabled>{monitorEntryLabels[mode]} · aguardando executor</option>}
              {[base, ...alternatives].map(option => <option key={option.policyRef} value={option.policyRef}>
                {monitorEntryLabels[monitorEntryMode(account.venue, option.policy)]}
              </option>)}
            </select>
          </label>}
          {!marketSupported && !published?.monitorExecution && published?.marketEntryUnavailableReason && (
            <p className="account-message" role="status">{published.marketEntryUnavailableReason}</p>
          )}
          <PolicySummary
            policy={proposal.policy}
            venue={account.venue}
            bingxSpreadWarningBps={account.bingxSpreadWarningBps}
            campaignId={proposal.campaignId}
            monitorExecution={proposal.monitorExecution}
            proposal
            preview={!signed}
            fromAlgoMaker
          />
        </>
      )}
      {status && (
        <p className="account-message" role="status">
          {status}
        </p>
      )}
      {liveMethods && !published && account.campaignPolicyError && (
        <p className="account-message" role="status">{account.campaignPolicyError}</p>
      )}
      {live && !research && hasSupportedAlternatives && <p className="account-message">
        Para trocar o modo de entrada, suspenda as entradas abaixo e autorize novamente esta campanha.
      </p>}
      {!viewingSubscription && onResearch && (
        <button type="button" className="st-action" onClick={onResearch}>
          Abrir /pesquisa
        </button>
      )}
      {canAuthorize && !research && !account.observing && (
        <button type="button" className="st-action" disabled={e.busy} onClick={observe}>
          Observe signals
        </button>
      )}
      {(reviewing || canStop) && (
        <form
          key={[
            account.id,
            account.venue,
            account.environment,
            research?.requestId,
            proposal?.policyRef,
            mode,
            account.mode,
            account.observing,
          ].join(':')}
          className="exec-section"
          aria-label={reviewing ? 'Trading authorization' : 'Disarm execution'}
          onSubmit={(event) => {
            event.preventDefault()
            const form = event.currentTarget
            const token = String(new FormData(form).get('authorization') ?? '')
            const stop =
              (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'stop'
            if (stop) {
              if (!canStop) return
              if (!(form.elements.namedItem('authorization') as HTMLInputElement).reportValidity())
                return
              void e.submit({ action: 'disarm', accountId: account.id }, token).then((ok) => {
                if (ok) form.reset()
              })
            } else if (canAuthorize && signed && !e.busy) {
              const command = research
                ? { action: 'arm-research' as const, researchRequestId: research.requestId }
                : { action: 'arm' as const }
              void e.submit(
                { ...command, accountId: account.id, policyRef: signed.policyRef },
                token,
              ).then((ok) => { if (ok) setPreference(null) })
            }
          }}
        >
          <h3>{reviewing ? 'Autorizar execução live' : 'Controle da execução'}</h3>
          <label>
            Local authorization token
            <input type="password" name="authorization" required autoComplete="off" />
          </label>
          {reviewing && proposal && (
            <>
              <label className="execution-consent">
                <input type="checkbox" disabled={e.busy} required />
                Autorizo a execução desta campanha em {target} com a política do AlgoMaker
                {proposal.policy.universe === 'intersection'
                  ? ', incluindo futuros pares elegíveis'
                  : ''}
                .
              </label>
              <button className="st-action st-action-accent" disabled={!canAuthorize || e.busy}>
                {research
                  ? 'Iniciar live na ' + venueName(account.venue)
                  : 'Arm ' + venueName(account.venue) + ' execution'}
              </button>
            </>
          )}
          {canStop && (
            <button
              type="submit"
              value="stop"
              formNoValidate
              className="st-action"
              disabled={e.busy}
            >
              {live ? 'Disarm entries · keep managing exits' : 'Stop signal observation'}
            </button>
          )}
        </form>
      )}
    </>
  )
}
