import { useState } from 'react'

type Row = Record<string, unknown>
const row = (x: unknown): Row => typeof x === 'object' && x !== null && !Array.isArray(x) ? x as Row : {}
const rows = (x: unknown) => Array.isArray(x) ? x.map(row) : []
const number = (x: unknown, digits = 4) => typeof x === 'number' && Number.isFinite(x)
  ? x.toLocaleString('pt-BR', { minimumFractionDigits: digits, maximumFractionDigits: digits }) : '—'
const title = (map: Record<string, string>, key: unknown) =>
  typeof key === 'string' ? (Object.hasOwn(map, key) ? map[key] : key) : '—'
const families = {
  trend: 'Tendência', momentum: 'Momentum', breakout: 'Rompimento',
  reversion: 'Reversão à média', structure: 'Estrutura', volatility: 'Volatilidade',
}
const labels = {
  'no-gross': 'Sem vantagem bruta observada', costs: 'Custos consumiram a vantagem',
  'not-persistent': 'Sem persistência posterior', 'positive-unselected': 'Positiva sem seleção demonstrada',
  preliminary: 'Seleção preliminar', insufficient: 'Evidência insuficiente',
}
const metrics = {
  stability: 'Estabilidade', sensitivity: 'Sensibilidade', drawdown: 'Drawdown', frequency: 'Frequência',
  pf: 'PF', costs: 'Custos relativos', expectancy: 'Expectativa', concentration: 'Concentração',
  sharpe: 'Sharpe', sortino: 'Sortino', recovery: 'Recuperação', calmar: 'Calmar',
}

function Details({ data }: { data: Row }) {
  const test = row(data.test), policies = row(data.policies), bridge = row(test.stages)
  const costs = [['reference', 'Referência'], ['spread', 'Spread'], ['slippage', 'Derrapagem'],
    ['rounding', 'Arredondamento'], ['fees', 'Taxas'], ['funding', 'Funding']]
  const comparisons = [['factory', 'Factory'], ['stability', 'Estabilidade'], ['sensitivity', 'Sensibilidade']]
  const rho = (values: unknown) => Array.isArray(values) ? values.map(v => number(v, 3)).join(' / ') : '—'
  if (!Object.keys(test).length) return <p>Sem dados suficientes para esta família.</p>
  return <>
    <h4>{title(families, data.family)} · {title(labels, data.diagnosis)}</h4>
    <p>{number(test.active, 0)} de {number(test.count, 0)} avaliações com operações · {number(test.trades, 0)} operações simuladas</p>
    <div className="ev-columns">
      <table>
        <caption>Resultado por etapa em USDT</caption>
        <thead><tr><th>Etapa</th><th>Saldo médio</th></tr></thead>
        <tbody>{costs.map(([k, name]) => <tr key={k}><th scope="row">{name}</th><td>{number(bridge[k])}</td></tr>)}</tbody>
      </table>
      <table>
        <caption>Persistência em USDT</caption>
        <thead><tr><th>Janela</th><th>Referência</th><th>Líquido</th></tr></thead>
        <tbody>{rows(data.windows).map((w, i) => <tr key={i}><th scope="row">{number(w.window, 0)}</th>
          <td>{number(w.reference)}</td><td>{number(w.net)}</td></tr>)}</tbody>
      </table>
    </div>
    <p>O funding tem sinal. A última etapa inclui todos os custos. Com taxas dobradas, a média seria {number(test.doubleFeeNet)} USDT.</p>
    <div className="ev-scroll"><table>
      <caption>Seleção contra sorteio das mesmas vagas</caption>
      <thead><tr><th>Política</th><th>Vagas</th><th>Líquido</th><th>Diferença</th><th>Cauda ajustada</th></tr></thead>
      <tbody>{comparisons.map(([k, name]) => {
        const item = row(policies[k])
        return <tr key={k}><th scope="row">{name}</th><td>{number(item.selected, 0)}</td>
          <td>{number(item.net)}</td><td>{number(item.lift)}</td><td>{number(item.adjusted, 3)}</td></tr>
      })}</tbody>
    </table></div>
    {row(policies.factory).selected === 0 && <p>O Factory não aprovou candidatas nesta família. Efeito seletivo indisponível.</p>}
    <details><summary>Orçamento e resultado da busca</summary>
      <div className="ev-scroll"><table>
        <caption>Melhor formação por método e média posterior em USDT</caption>
        <thead><tr><th>Método</th><th>Tentativas</th><th>Formação</th><th>Melhor sob sorteio</th><th>Posterior</th></tr></thead>
        <tbody>{rows(data.search).map((r, i) => <tr key={i}>
          <th scope="row">{title({ sample: 'Amostragem', grid: 'Grade' }, r.method)}</th>
          <td>{number(r.attempts, 0)}</td><td>{number(r.formation)}</td>
          <td>{number(r.nullBest)}</td><td>{number(r.test)}</td>
        </tr>)}</tbody>
      </table></div>
    </details>
    <details><summary>Associação das métricas por janela</summary>
      <div className="ev-scroll"><table>
        <caption>Spearman orientado pela hipótese, da primeira à última janela</caption>
        <thead><tr><th>Métrica</th><th>Com valor</th><th>Líquido</th><th>Positivo</th></tr></thead>
        <tbody>{Object.entries(row(data.metrics)).map(([k, v]) => <tr key={k}>
          <th scope="row">{title(metrics, k)}</th><td>{number(row(v).count, 0)}</td>
          <td>{rho(row(v).net)}</td><td>{rho(row(v).hit)}</td>
        </tr>)}</tbody>
      </table></div>
    </details>
  </>
}

export function Discovery({ study }: { study: unknown }) {
  const result = row(study), data = rows(result.families)
  const [index, select] = useState(0)
  if (!data.length) return <p role="alert">Relatório de famílias incompleto.</p>
  const count = (field: string) => data.reduce((sum, f) => {
    const value = row(f.test)[field]
    return typeof value === 'number' && Number.isFinite(value) ? sum + value : NaN
  }, 0)
  return <section className="ev-discovery" aria-label="Descoberta de vantagens entre famílias">
    <h3>Descoberta entre famílias</h3>
    <p>Exploração histórica Paper · {number(result.attempts, 0)} tentativas · {number(result.unique, 0)} regras distintas · {number(result.units, 0)} avaliações posteriores</p>
    <div className="ev-verdict">{[['Positivas na referência', 'grossPositive'], ['Consumidas pelos custos', 'consumed'],
      ['Positivas no líquido', 'positive']].map(([label, k]) => <div key={k}>
        <span>{label}</span><b>{number(count(k), 0)}</b>
      </div>)}</div>
    <div className="ev-scroll"><table className="ev-family-table">
      <caption>Média por estratégia e período em USDT</caption>
      <thead><tr><th>Família</th><th>Regras</th><th>Referência</th><th>Líquido</th><th>Dias sorteados</th><th>Factory</th></tr></thead>
      <tbody>{data.map((r, i) => <tr key={i} className={index === i ? 'ev-selected' : ''}>
        <th scope="row"><button type="button" aria-pressed={index === i} onClick={() => select(i)}>
          {title(families, r.family)}</button></th>
        <td data-label="Regras">{number(r.distinct, 0)}</td><td data-label="Referência">{number(row(r.test).reference)}</td>
        <td data-label="Líquido">{number(row(r.test).net)}</td><td data-label="Sorteio">{number(row(row(r.timing).net).control)}</td>
        <td data-label="Factory">{number(row(row(r.policies).factory).net)}</td>
      </tr>)}</tbody>
    </table></div>
    <p>Selecione uma família para ver os detalhes. O traço indica valor indisponível. O controle preserva os horários e a frequência das entradas.</p>
    <Details data={data[index]} key={index} />
    <p>{number(result.controls, 0)} sorteios · {number(result.tests, 0)} comparações · confirmação reservada. Nenhuma promoção automática.</p>
  </section>
}
