import { useState } from 'react'
import type { ResearchTarget } from './contract'
import { marketTitle, stockFilter, stockMarket, stockVenue, type MarketClass, type StockFilter, type StockVenue } from './stockUniverse'

type Choice = {
  marketClass?: MarketClass
  source: StockVenue | 'both'
  filter: StockFilter
  symbols: string
  paperVenue: StockVenue
}
const categoryLabels: Record<MarketClass, string> = {
  mixed: 'Cripto + ações individuais',
  all: 'Todos os perpétuos TradFi', stock: 'Ações individuais', commodity: 'Commodities',
  index: 'Índices', forex: 'Forex', etf: 'ETFs',
}
const categories = Object.keys(categoryLabels) as MarketClass[]
const line = new RegExp(
  '^(?<category>' + Object.values(marketTitle).join('|') + ')\\. ' +
  '(?<source>Fonte Bybit|Fonte BingX|Fontes Bybit e BingX)\\. Destino (?:Paper|Live) (?<destination>Bybit|BingX)\\. ' +
  '(?<filter>Todos os elegíveis da fonte|Somente a interseção verificada com o destino|Símbolos (?<symbols>[A-Z0-9., -]+))\\.$', 'm')

export function withStockUniverse(draft: string, target: ResearchTarget, choice?: Choice) {
  const base = draft.replace(line, '').trimEnd()
  if (!choice) return base
  const { marketClass = 'stock', source, filter, symbols, paperVenue } = choice
  if (marketClass === 'mixed' && (target.venue !== 'paper' || source !== 'bybit' || paperVenue !== 'bybit')) return null
  const list = symbols.toUpperCase().trim().split(/[\s,]+/)
  if (filter === 'list' && (list.some(s => !/^[A-Z0-9][A-Z0-9.-]{0,58}USDT$/.test(s) || /^\d+USDT$/.test(s)) ||
      new Set(list).size !== list.length)) return null
  const destination = target.venue === 'paper' ? 'Paper ' + stockVenue[paperVenue] : 'Live ' + stockVenue[target.venue]
  const selection = filter === 'list' ? 'Símbolos ' + list.join(', ') : stockFilter[filter]
  const origin = source === 'both' ? 'Fontes Bybit e BingX' : 'Fonte ' + stockVenue[source]
  const clause = marketTitle[marketClass] + '. ' + origin + '. Destino ' + destination + '. ' + selection + '.'
  return [base, clause].filter(Boolean).join('\n')
}

export function stockClause(draft: string) {
  return line.exec(draft)?.[0]
}

export function StockFields({ draft, target, apply }: {
  draft: string
  target: ResearchTarget
  apply: (draft: string) => void
}) {
  // Loading a sample or restoring a draft must reset the controls to its exact terms.
  return <Selection key={stockClause(draft)} draft={draft} target={target} apply={apply} />
}

function Selection({ draft, target, apply }: Parameters<typeof StockFields>[0]) {
  const previous = line.exec(draft)?.groups
  const [marketClass, chooseCategory] = useState<MarketClass>(
    categories.find(key => marketTitle[key] === previous?.category) ?? 'stock')
  const [source, chooseSource] = useState<Choice['source']>(
    previous?.source === 'Fontes Bybit e BingX' ? 'both' : previous?.source === 'Fonte BingX' ? 'bingx' : 'bybit')
  const [paperVenue, chooseVenue] = useState<StockVenue>(previous?.destination === 'BingX' ? 'bingx' : 'bybit')
  const [filter, chooseFilter] = useState<StockFilter>(previous?.symbols ? 'list'
    : previous?.filter === stockFilter.intersection ? 'intersection' : 'all')
  const [symbols, setSymbols] = useState(previous?.symbols ?? '')
  const updated = withStockUniverse(draft, target, { marketClass, source, paperVenue, filter, symbols })
  const paper = target.venue === 'paper'
  const mixed = marketClass === 'mixed'
  return <div className="tradfi-options">
    <div className="research-paper-fields">
      <label>Classe de ativo<select value={marketClass} onChange={e => {
        const category = e.target.value as MarketClass
        if (category === 'mixed') {
          chooseSource('bybit')
          chooseVenue('bybit')
        }
        chooseCategory(category)
      }}>
        {categories.map(key => <option key={key} value={key} disabled={key === 'mixed' && !paper}>{categoryLabels[key]}</option>)}
      </select></label>
      <label>Fonte do sinal<select value={source} disabled={mixed} onChange={e => chooseSource(e.target.value as Choice['source'])}>
        <option value="bybit">{stockMarket.bybit}</option><option value="bingx">{stockMarket.bingx}</option>
        <option value="both">Bybit e BingX · estudos separados</option>
      </select></label>
      <label>Universo<select value={filter} onChange={e => chooseFilter(e.target.value as StockFilter)}>
        {Object.entries(stockFilter).map(([value, title]) =>
          <option key={value} value={value}>{value === 'intersection' ? 'Interseção verificada com o destino' : title}</option>)}
      </select></label>
      {target.venue === 'paper' ? <label>Corretora simulada<select value={paperVenue} disabled={mixed} onChange={e => chooseVenue(e.target.value as StockVenue)}>
        <option value="bybit">Paper Bybit</option><option value="bingx">Paper BingX</option>
      </select></label> : <label>Destino da conta<input readOnly value={'Live ' + stockVenue[target.venue]} /></label>}
    </div>
    {filter === 'list' && <div className="research-paper-fields">
      <label>Símbolos em USDT, separados por vírgula
        <input value={symbols} onChange={e => setSymbols(e.target.value)} aria-invalid={updated === null}
          placeholder={mixed ? 'BTCUSDT, NVDAUSDT' : marketClass === 'all' ? 'AMDUSDT, XAUUSDT, CLUSDT' : marketClass === 'stock' ? 'AMDUSDT, NVDAUSDT'
            : marketClass === 'commodity' ? 'XAUUSDT, CLUSDT' : 'Símbolos da fonte selecionada'} />
      </label>
    </div>}
    {filter === 'list' && updated === null && <small role="status">Informe símbolos distintos e completos em USDT, sem nomes de exibição.</small>}
    <small>{mixed ? 'Paper Bybit reúne cripto e ações individuais em uma carteira, com saldo e vagas compartilhados.'
      : marketClass === 'all' ? 'Inclui todas as classes TradFi elegíveis.'
      : 'Somente ' + categoryLabels[marketClass].toLowerCase() + '.'}
      {filter === 'list' && ' Confira na prévia os símbolos nativos e as exclusões.'}</small>
    {source === 'both' && <small>O Factory usa uma fonte por campanha. Os estudos mantêm preços e custos separados.</small>}
    {(!paper || source !== paperVenue) &&
      <small>Homologação pendente. A prévia mantém a fonte escolhida e não autoriza ordens Live.</small>}
    <div className="research-editor-buttons">
      <button type="button" className="st-action" disabled={updated === null || updated === draft}
        onClick={() => { if (updated !== null) apply(updated) }}>Aplicar ao texto</button>
      {previous && <button type="button" className="worker-link"
        onClick={() => apply(withStockUniverse(draft, target)!)}>Remover do texto</button>}
    </div>
  </div>
}
