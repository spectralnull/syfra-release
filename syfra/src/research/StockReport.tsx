import { useState } from 'react'
import { instrumentClass, marketTitle, stockFilter, stockUniverse, stockVenue, type StockListing, type StockCoverage, type StockRoute, type StockUniverse } from './stockUniverse'
import './stockReport.css'

function utc(at: number | null) {
  return at !== null && at > 0 && at <= 8.64e15 ? new Date(at).toISOString().slice(0, 19).replace('T', ' ') + ' UTC' : null
}

function permission(value: boolean | null) {
  return value == null ? 'incerta' : value ? 'permitida' : 'restrita'
}

function reason(value: string) {
  const descriptions: Record<string, string> = {
    ambiguous_or_non_share: 'Ação individual não confirmada', not_individual_stock: 'Não é ação individual',
    not_tradfi: 'Fora do universo TradFi', missing_tradfi_classification: 'Classe TradFi indisponível',
    conflicting_tradfi_classification: 'Dados da categoria divergentes', market_class_mismatch: 'Classes incompatíveis',
    ambiguous_native_alias: 'Símbolo ambíguo no catálogo da fonte', outside_market_class: 'Fora da classe selecionada',
    not_stock: 'Outra classe de ativo', missing_individual_stock_review: 'Falta revisão da ação individual',
    ambiguous_destination: 'Múltiplos correspondentes no destino', missing_destination_listing: 'Sem par no destino',
    missing_destination_catalog: 'Catálogo do destino indisponível', unreviewed_equivalence: 'Equivalência sem revisão',
    incompatible_units_or_price_factor: 'Unidades ou fator de preço divergentes',
    share_identity_mismatch: 'Identidade da ação divergente', not_in_observed_catalog: 'Ausente no catálogo observado',
    prelisting_or_unverified: 'Pré-listagem ou negociação regular sem confirmação',
    stock_missing_funding: 'Funding ausente', stock_missing_mark: 'Série MARK incompleta',
    stock_discontinuity_requires_new_warmup: 'Descontinuidade exige novo aquecimento',
    stock_unknown_session: 'Calendário indisponível', stock_insufficient_sample: 'Histórico insuficiente',
    no_regular_history: 'Histórico regular indisponível', stock_unexpected_last_gap_or_unknown_session: 'Lacuna no LAST ou sessão desconhecida',
  }
  const key = value.split(':', 1)[0]
  return Object.hasOwn(descriptions, key) ? descriptions[key] + ' · ' + value : value
}

function Underlying({ item }: { item: StockListing }) {
  return <>
    <strong>{item.issuer ?? item.underlyingId ?? 'Subjacente indisponível'}</strong>
    <span>{instrumentClass[item.marketClass]}</span>
    <span>{[item.shareClass, item.referenceMarket, item.issuer && item.underlyingId].filter(Boolean).join(' · ')}</span>
  </>
}

function Contract({ item }: { item: StockListing }) {
  const state = item.session.state === 'open' ? 'aberta' : item.session.state === 'closed' ? 'fechada' : 'desconhecida'
  const next = utc(item.session.nextOpenMs)
  const observed = utc(item.observedAtMs)
  const from = utc(item.validFromMs), until = utc(item.validUntilMs)
  return <>
    <strong>{stockVenue[item.exchange]} · {item.symbol} · ID {item.listingId}</strong>
    {item.simulated && <span>Identidade simulada</span>}
    <span>{item.environment && item.environment + ' · '}Sessão {state} na seleção</span>
    {state === 'desconhecida' && <span>Calendário sem confirmação</span>}
    {next && <span>Próxima abertura · {next}</span>}
    <span>Abertura {permission(item.canOpen)} · saída {permission(item.canClose)} no catálogo</span>
    {observed && <span>Observação · {observed}</span>}
    {from && <span>Vigência desde {from}{until && ' até ' + until}</span>}
    <span>{item.unitsPerContract ?? '—'} un./contrato · fator de preço {item.priceFactor ?? '—'}</span>
  </>
}

function Coverage({ data }: { data?: StockCoverage }) {
  if (!data) return <>Cobertura pendente · histórico ainda sem validação</>
  const start = utc(data.regularStartMs)
  const status = data.status === 'insufficient_sample' ? 'Amostra insuficiente'
    : data.status === 'unavailable' ? 'Indisponível' : data.status === 'ok' ? 'Barras disponíveis' : data.status
  return <>
    <strong>{status ?? 'Cobertura pendente'} · {data.requestedDays ?? '—'} dias solicitados</strong>
    {data.reason && <span>{reason(data.reason)}</span>}
    {start && <span>Início regular · {start}</span>}
    <span>{data.validBars ?? '—'} / {data.expectedBars ?? '—'} barras · {data.sessions ?? '—'} sessões</span>
    <span>Aquecimento · {data.warmupBars ?? '—'} barras · Lacunas · {data.gaps ?? '—'}</span>
  </>
}

export function StockRouteDetails({ route }: { route?: StockRoute }) {
  if (!route) return null
  return <div className="stock-route" aria-label="Identidade do perpétuo TradFi">
    <div><Underlying item={route.instrument} /></div>
    <div>Sinal · <Contract item={route.instrument} /></div>
    <div>Destino · {route.mapping ? <Contract item={route.mapping} />
      : stockVenue[route.destination] + ' · ' + reason(route.unmapped ?? 'Equivalência pendente')}</div>
    <span>Seleção · {route.revision ?? '—'}</span>
  </div>
}

export function StockStudies({ studies }: { studies?: StockUniverse[] }) {
  return studies?.map(study => <StockReport key={study.source} universe={stockUniverse(study)} preview />) ?? null
}

export function StockReport({ universe, preview = false }: { universe?: StockUniverse; preview?: boolean }) {
  return universe ? <SelectionReport key={universe.revision} universe={universe} preview={preview} /> : null
}

function SelectionReport({ universe: u, preview }: { universe: StockUniverse; preview: boolean }) {
  const [search, setSearch] = useState('')
  const [expanded, setExpanded] = useState(preview)
  const [limit, setLimit] = useState(50)
  const { counts } = u
  const query = search.trim().toLowerCase()
  const aliases = new Map<string, string[]>()
  if (expanded) for (const [alias, native] of Object.entries(u.aliases)) {
    if (alias !== native) aliases.set(native, [...(aliases.get(native) ?? []), alias])
  }
  const rows = !expanded ? [] : [...new Set([...u.symbols, ...Object.keys(u.exclusions)])].filter(key => {
    if (!query) return true
    const origin = u.instruments[key], destination = u.mappings[key]
    return [key, aliases.get(key), u.crypto?.[key] && 'Cripto', u.crypto?.[key]?.listingId,
      origin && instrumentClass[origin.marketClass], origin?.issuer,
      origin?.underlyingId, origin?.listingId, destination?.symbol, destination?.listingId,
      u.exclusions[key], u.unmapped[key]].join(' ').toLowerCase().includes(query)
  })
  return <details className="stock-report" open={expanded} onToggle={e => setExpanded(e.currentTarget.open)}>
    <summary>{marketTitle[u.marketClass]} · {stockVenue[u.source]} → {u.mode === 'paper' ? 'Paper' : 'Live'} {stockVenue[u.destination]} · {counts.eligible ?? '—'} elegíveis</summary>
    {expanded && <>
    <div className="stock-statistics">
      <span>{stockFilter[u.filter]} · {u.accountId ?? 'Conta pendente'} · {u.environment ?? 'Ambiente pendente'}</span>
      {u.crypto && <span>{Object.keys(u.crypto).length} cripto · {Object.keys(u.instruments).length} ações individuais · carteira e vagas compartilhadas</span>}
      <span>Catálogo {u.sourceRevision ?? 'indisponível'} · classificação inicial {counts.classified ?? '—'}</span>
      {Object.keys(u.classCounts).length > 0 && <span>Classes no catálogo · {Object.entries(u.classCounts)
        .map(([key, n]) => instrumentClass[key as keyof typeof instrumentClass] + ' ' + n).join(' · ')}</span>}
      <span>Seleção {u.revision} · {utc(u.asOfMs) ?? 'Horário indisponível'}</span>
      <span>Listados {counts.listed ?? '—'} · Elegíveis {counts.eligible ?? '—'} · Aprovados {counts.approved ?? '—'}</span>
      <span>{stockVenue[u.destination]} · Com par {counts.mapped ?? '—'} · Executáveis {counts.executable ?? '—'}</span>
      {u.replayGap && <span>Replay do destino · {u.replayGap}</span>}
      <span>Homologação operacional pendente. O mapeamento não autoriza entradas Live.</span>
      <input type="search" aria-label={'Filtrar ' + marketTitle[u.marketClass]} value={search}
        placeholder="Símbolo, classe, emissor, ID ou motivo…" onChange={e => {
          setSearch(e.target.value)
          setLimit(50)
        }} />
    </div>
    <div className="stock-table" tabIndex={0} role="region" aria-label="Contratos e cobertura">
      <table>
        <thead><tr><th scope="col">Subjacente</th><th scope="col">Sinal · {stockVenue[u.source]}</th>
          <th scope="col">Execução · {stockVenue[u.destination]}</th><th scope="col">Histórico da fonte</th></tr></thead>
        <tbody>{rows.slice(0, limit).map(symbol => {
          const source = Object.hasOwn(u.instruments, symbol) ? u.instruments[symbol] : undefined
          const destination = u.mappings[symbol]
          const requested = aliases.get(symbol)?.map(alias => <span key={alias}>{alias} → {symbol}</span>)
          const crypto = u.crypto?.[symbol]
          if (crypto) return <tr key={symbol}>
            <th scope="row">{symbol}<span>Cripto</span></th>
            <td>Bybit · {symbol} · ID {crypto.listingId ?? '—'}<span>Desde {utc(crypto.launchTimeMs)}</span></td>
            <td>Paper Bybit · {symbol}</td><td>Histórico cripto do Factory</td>
          </tr>
          if (!source) return <tr key={symbol}>
            <th scope="row">{symbol}{requested}</th><td colSpan={3}>{reason(u.exclusions[symbol] ?? 'Identidade indisponível')}</td>
          </tr>
          return <tr key={symbol}>
            <th scope="row"><Underlying item={source} />{requested}</th>
            <td><Contract item={source} /></td>
            <td>{destination ? <Contract item={destination} /> : reason(u.unmapped[symbol] ?? 'Equivalência pendente')}
              {u.exclusions[symbol] && <span>{reason(u.exclusions[symbol])}</span>}</td>
            <td><Coverage data={u.coverage[symbol]} /></td>
          </tr>
        })}</tbody>
      </table>
      {rows.length > limit && <button type="button" className="worker-link" onClick={() => setLimit(limit + 50)}>
        Mostrar mais · {limit} de {rows.length} registros
      </button>}
      {!rows.length && <p>{query ? 'Sem correspondência para o filtro.' : 'Sem registros publicados.'}</p>}
    </div>
    </>}
  </details>
}
