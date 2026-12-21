import { expect, it } from 'vitest'
import { mssResearchExample, occPaperExample, paperResearchExample, smaPaperExample } from './example'

it('binds OCC to the selected Paper wallet without inheriting Sweep terms', () => {
  const text = occPaperExample('test-wallet')
  for (const term of ['OCC EMA V1', 'QI_OCC_EMA', 'AlgoMaker', '15 minutos', 'EMA 726', 'Stop and Reverse',
    '100 USDT', '90 dias', '3.630 candles', '> 1,20', '< 10%', '4 núcleos', 'Paper test-wallet', '1×'])
    expect(text).toContain(term)
  expect(text).not.toMatch(/BingX|live|Sweep|10x/i)
  expect(occPaperExample(null)).toContain('Paper selecionada na topbar')
})

it('binds the SMA 2h example to a named paper wallet and the delayed bracket', () => {
  const text = smaPaperExample('00-paper-wallet')
  for (const term of ['SMA Crossover', '2h', 'BTCUSDT', 'fechamento do candle seguinte', '00-paper-wallet'])
    expect(text).toContain(term)
  expect(text).not.toContain('Sweep')
})

it('changes only the signal candle duration in the selected Paper wallet example', () => {
  const legacy = paperResearchExample('00-paper-wallet')
  const twoHours = paperResearchExample('00-paper-wallet', '2h')
  expect(legacy).toBe(paperResearchExample('00-paper-wallet', '15m'))
  expect(twoHours).toContain('candles fechados de 2 horas')
  expect(twoHours).not.toContain('15 minutos')
  expect(twoHours).toContain('até 120 segundos após o fechamento')
  expect(twoHours).toContain('carteira paper 00-paper-wallet')
  expect(twoHours.replace('2 horas', '15 minutos')).toBe(legacy)
})

it('uses the standalone versioned MSS signal with separate BingX live terms', () => {
  const paper = mssResearchExample('paper')
  const bingx = mssResearchExample('bingx')
  for (const term of ['market_structure_shift@1.0.0', 'Balanced', 'valid=1', 'bullish_mss', 'bearish_mss',
    '100 USDT', 'todo o patrimônio disponível']) expect(paper).toContain(term)
  expect(paper).toContain('No destino Paper, simule as ordens do Monitor na carteira selecionada.')
  expect(paper).not.toContain('BingX')
  expect(bingx.split('\n\n', 3)).toEqual(paper.split('\n\n', 3))
  for (const term of ['5 posições simultâneas', '5 parcelas iguais', '15 bps no livro da BingX', '120 segundos'])
    expect(bingx).toContain(term)
})
