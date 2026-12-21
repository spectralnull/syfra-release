import { useState } from 'react'
import { paperOrderLabels } from '../execution/paperOrderModes'
import type { PaperOrderMode } from './contract'

const header = 'Configuração de execução Paper (substitui escolhas anteriores):'
const footer = 'Fim da configuração de execução Paper.'

function paperBlock(draft: string) {
  const lines = draft.split('\n')
  const start = lines.indexOf(header)
  const end = start < 0 ? -1 : lines.indexOf(footer, start + 1)
  return { lines, start, end }
}

export function paperClause(draft: string) {
  const { lines, start, end } = paperBlock(draft)
  return end > start ? lines.slice(start, end + 1).join('\n') : undefined
}

export function applyPaperExecution(draft: string, terms: string) {
  const { lines, start, end } = paperBlock(draft)
  const block = [header, terms, footer].join('\n')
  if (end > start) {
    if (!terms && end === lines.length - 1 && lines[start - 1] === '')
      return lines.slice(0, start - 1).join('\n')
    lines.splice(start, end - start + 1, ...(terms ? [block] : []))
    return lines.join('\n')
  }
  if (!terms) return draft
  return draft.trimEnd() ? draft.trimEnd() + '\n\n' + block : block
}

const methods = Object.keys(paperOrderLabels) as PaperOrderMode[]
const method = (key: PaperOrderMode) => key === 'limit_gtc' ? 'Limit Order GTC' : paperOrderLabels[key]

export function PaperExecutionFields({ draft = '', apply }: { draft?: string; apply: (draft: string) => void }) {
  const previous = paperClause(draft)
  const read = (leg: string): PaperOrderMode | '' => methods.find(key => previous?.includes(leg + ' com ' + method(key) + ' no Paper.')) ?? ''
  const [entry, setEntry] = useState(() => read('Entrada'))
  const [exit, setExit] = useState(() => read('Saída'))
  const [stop, setStop] = useState(() => read('Stop'))
  const [multiple, setMultiple] = useState(() => previous?.match(/fixe o alvo em ([\d.,]+)R/)?.[1] ?? '')
  const reward = Number(multiple.replace(',', '.'))
  const valid = !multiple || (/^\d+(?:[.,]\d+)?$/.test(multiple) && Number.isFinite(reward) && reward > 0)
  const options = Object.entries(paperOrderLabels).map(([key, label]) =>
    <option key={key} value={key}>{label}</option>)
  const terms = [
    entry && 'Entrada com ' + method(entry) + ' no Paper.',
    exit && 'Saída com ' + method(exit) + ' no Paper.',
    stop && 'Stop com ' + method(stop) + ' no Paper.',
    multiple && 'Use stop no extremo do candle de sweep e fixe o alvo em ' + multiple + 'R a partir do preço de entrada executado.',
  ].filter(Boolean).join('\n')
  const updated = applyPaperExecution(draft, terms)
  return <>
    <div className="research-paper-fields">
      <label>Entrada<select aria-label="Método de entrada paper" value={entry} onChange={e => setEntry(e.target.value as typeof entry)}>
        <option value="">Definir no texto</option>{options}
      </select></label>
      <label>Saída por tempo ou alvo<select aria-label="Método de saída paper" value={exit} onChange={e => setExit(e.target.value as typeof exit)}>
        <option value="">Definir no texto</option>{options}
      </select></label>
      <label>Ordem no stop<select aria-label="Método do stop paper" value={stop} onChange={e => setStop(e.target.value as typeof stop)}>
        <option value="">Definir no texto</option>{options}
      </select></label>
      <label>Alvo em R<input type="text" inputMode="decimal" placeholder="Ex. 6" value={multiple}
        aria-invalid={!valid} onChange={e => setMultiple(e.target.value)} /></label>
    </div>
    {!valid && <small role="status">Informe um alvo em R maior que zero.</small>}
    <small>Para escolher a ordem no stop, defina o stop no extremo do sweep e o alvo em R. O stop usa o preço LAST como gatilho. Uma saída limite pode continuar aberta após o disparo.</small>
    <div className="research-editor-buttons">
      <button type="button" className="st-action" disabled={!valid || !terms || updated === draft}
        onClick={() => apply(updated)}>Aplicar ao texto</button>
      {previous && <button type="button" className="worker-link"
        onClick={() => apply(applyPaperExecution(draft, ''))}>Remover do texto</button>}
    </div>
  </>
}
