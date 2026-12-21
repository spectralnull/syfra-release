import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { EvidenceReader, EvidenceSummary, readEvidence } from './Evidence'

const sample = {
  schema: 1, resultHash: 'a'.repeat(64), timestamp: '2026-01-01T00:00:00Z',
  verdict: { technical: 'pass', quantitative: 'pass', economic: 'benefit', operational: 'unobserved', authorization: 'none' },
  plan: { kind: 'synthetic', tasks: [], issues: [], impact: { change: ['compiled'] },
    base: { change: { effective: 'previous' } }, candidate: { change: { effective: 'current' } },
    files: {}, sources: {} },
  results: [{ check: 'replay', status: 'pass', version: 2, subjects: { change: [] },
    data: { firstDifference: 'first', trace: [{ id: 'first', base: { net: 1 }, candidate: { net: 2 } }] } }],
}

describe('offline evidence', () => {
  it('displays an isolated portfolio and rejects a reference to a different revision', () => {
    const preview = { revision:'e'.repeat(64), sha256:'c'.repeat(64), bankId:'b', recordId:'r', end:123,
      policy:{authorization:'none',venue:'paper'}, members:[{key:'a',symbol:'ABCUSDT',interval:'1h',name:'ABC'}] }
    const job = {bankId:'b',recordId:'r',period:{revision:preview.revision},report:{approval:['Histórico incompleto']},
      results:[{key:'a', parity:true, warmup:8,required:28}]}
    const sample = {schema:'alg.v1', preview, job, authorization:'none'}
    const report = readEvidence(JSON.stringify(sample))
    const html = renderToStaticMarkup(<EvidenceSummary report={report}/>)
    expect(html).toContain('Histórico incompleto')
    expect(html).toContain('ABCUSDT')
    job.period.revision = 'a'.repeat(64)
    expect(() => readEvidence(JSON.stringify(sample))).toThrow()
  })
  it('requires an explicit local file and never offers account authorization', () => {
    const html = renderToStaticMarkup(<EvidenceReader />)
    expect(html).toContain('type="file"')
    expect(html).toContain('Sem autorização financeira')
    expect(html).not.toContain('<form')
    for (const invalid of [null, {}, { ...sample, schema: 9 }, { ...sample, verdict: { ...sample.verdict, authorization: 'yes' } }])
      expect(() => readEvidence(JSON.stringify(invalid))).toThrow()
  })
  it('preserves the origin, independent verdicts, versions and first divergent decision', () => {
    const report = readEvidence(JSON.stringify(sample))
    const html = renderToStaticMarkup(<EvidenceSummary report={report} />)
    for (const label of ['sintética', 'unobserved', 'benefit', 'previous', 'current', 'Primeira divergência', 'net 2'])
      expect(html).toContain(label)
  })
})

describe('family discovery evidence', () => {
  it('distinguishes no selections from zero net and shows costs without approval actions', () => {
    const study = {
      units: 4, attempts: 6, unique: 3, controls: 999, tests: 30,
      families: [{ family: 'trend', diagnosis: 'costs', distinct: 3,
        policies: { factory: { selected: 0, net: null } }, windows: [{ window: 1, reference: 1, net: 0 }],
        test: { count: 4, grossPositive: 2, consumed: 1, positive: 1, active: 3, trades: 9,
          reference: 1, net: 0, stages: { reference: 1, fees: 0.25, funding: 0 } },
        metrics: { sensitivity: { count: 3, net: [0, null], hit: [null, 1] } } }],
    }
    const input = { ...sample, results: [{ ...sample.results[0], check: 'family-discovery', data: { study } }] }
    const html = renderToStaticMarkup(<EvidenceSummary report={readEvidence(JSON.stringify(input))} />)
    for (const term of ['Tendência', 'Custos consumiram', 'Derrapagem', '0,2500', '0,000 / —',
      'O Factory não aprovou', 'confirmação reservada']) expect(html).toContain(term)
    expect(html).not.toContain('<form')
    expect(html).not.toContain('NaN')
  })
})

describe('opportunity evidence', () => {
  it('separates executable outcomes, unavailable ratios, intrabar ambiguity and behavioral overlap', () => {
    const study = {
      coverage: { uniqueEvents: 80, complete: 400, ambiguous: 27, attempts: 3, rules: 2 },
      effects: [{ family: 'reversion', minutes: 15, mode: 'both', horizon: 16, n: 72, reference: 2,
        control: 3, lift: -1, net: -5, giveback: 0.44, adjusted: 1, diagnosis: 'undemonstrated',
        regime: ['down'], costs: true, mfe: 12, mae: -17, theoretical: 2.2, windowLifts: [3,4,-5],
        medians: { timeMfe: 1.5, efficiency: -0.2 }, metrics: { net: { perTrade: -0.25 }, marginBps: -3.35 } }],
      baseline: { reversion: { gross: { money: 0, turnoverBps: -2.56, perTrade: null } } },
      behavior: { persistence: [329,43,22,2], persistentPairs: [{asset:'DOGEUSDT',hold:16,
        shared:8, entries:8/9, redundant:true, left:'RSI27', right:'RSI28'}] },
    }
    const doc = { ...sample, results: [{ ...sample.results[0], check: 'opportunity-paths', data: { study } }] }
    const html = renderToStaticMarkup(<EvidenceSummary report={readEvidence(JSON.stringify(doc))} />)
    for (const label of ['Ordem ambígua', 'H16', 'MFE bps', 'MAE bps', 'Líquido simulado', 'DOGEUSDT',
      '8 entradas em comum', '88,9%', '-2,56', 'Sem evidência de vantagem', 'Forte sobreposição', '—',
      '3,00 / 4,00 / -5,00', '-20,0%', 'Exposição e custo de equilíbrio', '-3,35', 'saldo bruto consumido'])
      expect(html).toContain(label)
    expect(html).not.toMatch(/NaN|Infinity|<form|<script/)
  })
})
