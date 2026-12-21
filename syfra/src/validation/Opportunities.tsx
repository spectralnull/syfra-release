import { useState } from 'react'

type Row = Record<string, unknown>
const row = (v: unknown): Row => typeof v === 'object' && v !== null && !Array.isArray(v) ? v as Row : {}
const rows = (v: unknown): Row[] => Array.isArray(v) ? v.map(row) : []
const num = (v: unknown, decimals = 2) => typeof v === 'number' && Number.isFinite(v)
  ? v.toLocaleString('pt-BR', { minimumFractionDigits: decimals, maximumFractionDigits: decimals }) : '—'
const pct = (v: unknown) => typeof v === 'number' ? num(100 * v, 1) + '%' : '—'
const label = (names: Record<string, string>, k: unknown) =>
  typeof k === 'string' ? (Object.hasOwn(names, k) ? names[k] : k) : '—'
const names = { trend: 'Tendência', structure: 'Estrutura', breakout: 'Rompimento', recovery: 'Retorno do CCI',
  reversion: 'Reversão à média', volatility: 'Volatilidade', momentum: 'Momentum' }
const modes = { long: 'Compras', short: 'Vendas', both: 'Ambas' }
const regimes = { up: 'alta', down: 'baixa', flat: 'lateral', expanding: 'expansão',
  contracting: 'contração', steady: 'volatilidade estável', high: 'liquidez alta', low: 'liquidez baixa' }
const diagnostics = { possible: 'Possível vantagem', insufficient: 'Cobertura insuficiente',
  undemonstrated: 'Sem evidência de vantagem' }

function Baseline({ study }: { study: Row }) {
  const [measure, change] = useState('gross')
  const behavior = row(study.behavior)
  const persistence = Array.isArray(behavior.persistence) ? behavior.persistence : []
  return <>
    <details open>
      <summary>Resultado por exposição · fase 3.5</summary>
      <label>Resultado
        <select value={measure} onChange={e => change(e.currentTarget.value)}>
          <option value="gross">Bruto de referência</option><option value="net">Líquido</option>
        </select>
      </label>
      <div className="ev-scroll" tabIndex={0}><table>
        <caption>USDT, pontos-base sobre o giro e sobre o valor das entradas</caption>
        <thead><tr><th>Família</th><th>Total</th><th>Por op.</th><th>Giro bps</th><th>Entrada bps</th><th>USDT/h</th><th>Limite bps</th></tr></thead>
        <tbody>{Object.entries(row(study.baseline)).map(([key, info]) => {
          const unit = row(row(info)[measure])
          return <tr key={key}><th scope="row">{label(names, key)}</th>
            <td>{num(unit.money)}</td><td>{num(unit.perTrade, 4)}</td><td>{num(unit.turnoverBps)}</td>
            <td>{num(unit.exposureBps)}</td><td>{num(unit.perHour, 4)}</td><td>{num(row(info).breakEvenBps)}</td>
          </tr>
        })}</tbody>
      </table></div>
      <p>Limite de custo total até o equilíbrio. O traço indica ausência de margem positiva ou de denominador.</p>
    </details>
    <details open>
      <summary>Redundância e persistência</summary>
      <p>Fase 3.5 · combinações por número de janelas positivas</p>
      <div className="ev-verdict">{persistence.map((n, i) => <div key={i}>
        <span>{i === 1 ? '1 janela' : i + ' janelas'}</span><b>{num(n, 0)}</b>
      </div>)}</div>
      {rows(behavior.persistentPairs).map((pair, i) => <div key={i}>
        <h4>{String(pair.asset)} · T{num(pair.hold, 0)} · par positivo em todas as janelas</h4>
        <p>{num(pair.shared, 0)} entradas em comum · coincidência de sinais {pct(pair.signals)} ·
          de entradas {pct(pair.entries)} · de posições {pct(pair.positions)}</p>
        <p>Exposição simultânea {num(pair.simultaneousHours)} h · correlação diária {num(pair.pnlCorrelation, 3)} ·
          correlação das perdas {num(pair.lossCorrelation, 3)}</p>
        <p>{pair.exact === true ? 'Mesmas operações' : pair.redundant === true ? 'Forte sobreposição' : 'Equivalência inconclusiva'}</p>
        <code>{String(pair.left)}<br />{String(pair.right)}</code>
      </div>)}
      <p>Fase 4 · {num(row(study.coverage).similar, 0)} pares com forte sobreposição entre {num(row(study.coverage).pairs, 0)} comparações no horizonte de referência.
        Houve {num(row(study.coverage).exact, 0)} pares com operações idênticas, incluindo séries curtas.</p>
    </details>
  </>
}

function PathDetails({ shown }: { shown: Row[] }) {
  if (!shown.some(r => r.metrics)) return null
  return <>
    <details><summary>Trajetória e estabilidade por janela</summary>
      <div className="ev-scroll" tabIndex={0}><table>
        <caption>Retorno teórico médio e diferenças brutas contra o controle em bps</caption>
        <thead><tr><th>H</th><th>Teórico</th><th>Diferença por janela</th><th>Maior ativo</th><th>Ordem incerta</th></tr></thead>
        <tbody>{shown.map((r, i) => <tr key={i}>
          <th scope="row">{num(r.horizon, 0)}</th><td>{num(r.theoretical)}</td>
          <td>{Array.isArray(r.windowLifts) ? r.windowLifts.map(v => num(v)).join(' / ') : '—'}</td>
          <td>{pct(r.assetShare)}</td><td>{num(r.ambiguous, 0)}</td>
        </tr>)}</tbody>
      </table></div>
      <div className="ev-scroll" tabIndex={0}><table>
        <caption>Medianas dos limites superiores dos tempos e dos movimentos observados</caption>
        <thead><tr><th>H</th><th>Até MFE h</th><th>Até MAE h</th><th>Recuperação bps</th><th>Devolução bps</th><th>Eficiência</th></tr></thead>
        <tbody>{shown.map((r, i) => {
          const m = row(r.medians)
          return <tr key={i}>
            <th scope="row">{num(r.horizon, 0)}</th><td>{num(m.timeMfe)}</td><td>{num(m.timeMae)}</td>
            <td>{num(m.recovery)}</td><td>{num(m.giveback)}</td><td>{pct(m.efficiency)}</td>
          </tr>
        })}</tbody>
      </table></div>
      <p>A eficiência divide o movimento final pela excursão favorável, quando positiva. Pode ser negativa.</p>
    </details>
    <details><summary>Exposição e custo de equilíbrio</summary>
      <div className="ev-scroll" tabIndex={0}><table>
        <caption>Líquido simulado em USDT e pontos-base. Limite e margem em bps do giro.</caption>
        <thead><tr><th>H</th><th>Total</th><th>Por evento</th><th>Entrada bps</th><th>USDT/h</th><th>Limite</th><th>Custo</th><th>Margem</th></tr></thead>
        <tbody>{shown.map((r, i) => {
          const m = row(r.metrics), net = row(m.net)
          return <tr key={i}>
            <th scope="row">{num(r.horizon, 0)}</th><td>{num(net.money)}</td><td>{num(net.perTrade, 4)}</td>
            <td>{num(net.exposureBps)}</td><td>{num(net.perHour, 4)}</td>
            <td>{num(m.breakEvenBps)}</td><td>{num(m.costBps)}</td><td>{num(m.marginBps)}</td>
          </tr>
        })}</tbody>
      </table></div>
      <p>As taxas usam os totais de cada horizonte. Os eventos podem se sobrepor. A soma não representa uma conta.</p>
    </details>
  </>
}

export function Opportunities({ study }: { study: unknown }) {
  const data = row(study), effects = rows(data.effects), coverage = row(data.coverage)
  const [family, setFamily] = useState('')
  const [mode, setMode] = useState('both')
  const [frame, setFrame] = useState('15')
  const families = Array.from(new Set(effects.map(r => r.family).filter((x): x is string => typeof x === 'string')))
  if (!families.length) return <p role="alert">Relatório de oportunidades incompleto.</p>
  const chosen = family || families[0]
  const frames = Array.from(new Set(effects.filter(r => r.family === chosen).map(r => String(r.minutes))))
  const current = frames.includes(frame) ? frame : frames[0]
  const shown = effects.filter(r => r.family === chosen && r.mode === mode && String(r.minutes) === current)
  const scale = Math.max(0.01, ...shown.flatMap(r => [r.reference, r.control, r.net]).map(v => typeof v === 'number' ? Math.abs(v) : 0))
  const findings = shown.filter(r => Array.isArray(r.regime) && r.regime.length)
  return <section className="ev-discovery ev-opportunities" aria-label="Qualidade das oportunidades de mercado">
    <h3>Qualidade das oportunidades</h3>
    <p>Exploração histórica · {num(coverage.attempts, 0)} tentativas · {num(coverage.rules, 0)} regras distintas · {num(effects.length, 0)} comparações</p>
    <div className="ev-verdict">
      <div><span>Eventos únicos</span><b>{num(coverage.uniqueEvents, 0)}</b></div>
      <div><span>Trajetórias completas</span><b>{num(coverage.complete, 0)}</b></div>
      <div><span>Ordem ambígua</span><b>{num(coverage.ambiguous, 0)}</b></div>
    </div>
    <div className="ev-pickers">
      <label>Família<select value={chosen} onChange={e => setFamily(e.currentTarget.value)}>
        {families.map(k => <option key={k} value={k}>{label(names, k)}</option>)}
      </select></label>
      <label>Direção<select value={mode} onChange={e => setMode(e.currentTarget.value)}>
        {Object.entries(modes).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
      </select></label>
      <label>Intervalo<select value={current} onChange={e => setFrame(e.currentTarget.value)}>
        {frames.map(x => <option key={x} value={x}>{x} min</option>)}
      </select></label>
    </div>
    <h4>Trajetória média em pontos-base</h4>
    <div className="ev-key">{['Referência', 'Controle', 'Líquido simulado'].map((s, i) =>
      <span key={i}><i className={'ev-ink-' + i} />{s}</span>)}</div>
    {shown.map((r, i) => <div className="ev-horizon" key={i}>
      <b>H{num(r.horizon, 0)}</b>
      <div className="ev-track" aria-hidden="true">{[r.reference, r.control, r.net].map((v, j) => {
        const half = typeof v === 'number' ? 50 * v / scale : 0
        return <i key={j} className={'ev-ink-' + j} style={{ width: Math.abs(half) + '%', left: Math.min(50, 50 + half) + '%' }} />
      })}</div>
      <div className="ev-returns"><span>{num(r.reference)}</span><span>{num(r.control)}</span><span>{num(r.net)}</span></div>
    </div>)}
    <p>H indica a quantidade de candles. A linha central indica zero. O controle desloca blocos de dias e mantém o horário e a direção.</p>
    <div className="ev-scroll" tabIndex={0}><table>
      <caption>Excursão média, diferença da referência contra controle e cauda ajustada</caption>
      <thead><tr><th>H</th><th>Eventos</th><th>MFE bps</th><th>MAE bps</th><th>Dif. bps</th><th>Cauda</th><th>Entrada</th></tr></thead>
      <tbody>{shown.map((r, i) => <tr key={i}>
        <th scope="row">{num(r.horizon, 0)}</th><td>{num(r.n, 0)}</td><td>{num(r.mfe)}</td><td>{num(r.mae)}</td>
        <td>{num(r.lift)}</td><td>{num(r.adjusted, 4)}</td><td>{label(diagnostics, r.diagnosis)}</td>
      </tr>)}</tbody>
    </table></div>
    <p>Os extremos favoráveis e adversos descrevem o percurso. Não são preços garantidos de saída.</p>
    <PathDetails shown={shown} />
    <details><summary>Devolução, custos e regimes</summary>
      {shown.map((r, i) => <p key={i}>H{num(r.horizon, 0)} · devolução de pelo menos 75% em {pct(r.giveback)} dos movimentos favoráveis
        {r.costs === true && ' · saldo bruto consumido pelos custos'}</p>)}
      {findings.map((r, i) => <p key={i}>H{num(r.horizon, 0)} · associação descritiva em {(r.regime as unknown[]).map(x => label(regimes, x)).join(', ')}</p>)}
      {!findings.length && <p>Sem associação recorrente identificada nos regimes avaliados.</p>}
      <p>Regimes observacionais. Sem série de liquidez comparável.</p>
    </details>
    <Baseline study={data} />
  </section>
}
