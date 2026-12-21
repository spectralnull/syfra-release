import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { applyPaperExecution, paperClause, PaperExecutionFields } from './PaperExecutionFields'

it('offers the four execution methods independently on the entry, exit and protective stop', () => {
  const html = renderToStaticMarkup(<PaperExecutionFields apply={() => {}} />)
  for (const value of ['market', 'limit_gtc', 'chase_once', 'chase_continuous']) {
    expect(html.split('value="' + value + '"')).toHaveLength(4)
  }
})

it('replaces the previous choices and preserves text written before and after them', () => {
  const initial = applyPaperExecution('Use a carteira do teste.', 'Entrada com Market Order no Paper.')
  const changed = applyPaperExecution(initial + '\nUse 2 CPUs.', 'Saída com Chase Order contínuo no Paper.')
  expect(changed.split('Configuração de execução Paper')).toHaveLength(2)
  expect(changed).not.toContain('Market Order')
  expect(changed).toContain('Saída com Chase Order contínuo')
  expect(changed.startsWith('Use a carteira do teste.')).toBe(true)
  expect(changed.endsWith('\nUse 2 CPUs.')).toBe(true)
})

it('removes only a complete Paper block and preserves unrelated text', () => {
  const draft = 'Regra original.'
  const inserted = applyPaperExecution(draft, 'Entrada com Market Order no Paper.')
  expect(applyPaperExecution(inserted, '')).toBe(draft)
  expect(applyPaperExecution(inserted + '\nUm comentário.', '')).toBe(draft + '\n\nUm comentário.')
  const incomplete = inserted.slice(0, -1)
  expect(paperClause(incomplete)).toBeUndefined()
  expect(applyPaperExecution(incomplete, '')).toBe(incomplete)
})
