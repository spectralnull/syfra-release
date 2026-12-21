import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { DatabankPortfolio, isPortfolioText } from './DatabankPortfolio'

it('routes imported research to review without touching a selected Live account', () => {
  const text = 'Use a carteira Pole Position do Databank do AlgoMaker. Não autorize Live.'
  expect(isPortfolioText(text)).toBe(true)
  expect(isPortfolioText('Reproduza setup.alg')).toBe(true)
  expect(isPortfolioText('Sweep V6-A em 15m. Monitor Paper.')).toBe(false)
  const html = renderToStaticMarkup(<DatabankPortfolio text={text} />)
  expect(html).toContain('Verificar carteira')
  expect(html).not.toContain('Solicitar autorização Live')
})
it('offers explicit terms and no preset approval on an arbitrary bank', () => {
  const html = renderToStaticMarkup(<DatabankPortfolio record={{ bankId: 'b', recordId: 'a' }} />)
  for (const field of [
    'Criar campanha',
    'Datas UTC',
    'Proporcional',
    'Shadow',
    'WhatIf',
    'Verificar compatibilidade',
  ])
    expect(html).toContain(field)
})
