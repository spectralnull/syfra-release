import { useState } from 'react'

const pattern = /(?:^|\n)Saída por ROI do Syfra\.[\s\S]*?Fim da saída por ROI\./g

export function roiClause(draft: string) {
  return draft.match(pattern)?.[0]
}

export function withRoiExit(text: string, limit: string, basis: string, mode: string) {
  const base = text.replace(pattern, '').trimEnd()
  if (!limit) return base
  const rule = 'Take Profit de ' + limit + '% de ROI bruto sobre a margem inicial da posição pelo preço ' + basis
  const clause = mode === 'mixed'
    ? 'Para T8 utilize ' + rule + ' ou encerramento após oito candles, o que ocorrer primeiro. Para T16 preserve exclusivamente a saída temporal.'
    : mode === 'only' ? 'Utilize somente ' + rule + ', sem saída temporal.'
    : 'Utilize ' + rule + ' ou a saída temporal, o que ocorrer primeiro.'
  return [base, 'Saída por ROI do Syfra.', clause, 'Fim da saída por ROI.'].filter(Boolean).join('\n')
}

export function RoiExitFields({ draft, apply }: { draft: string; apply: (terms: string) => void }) {
  const previous = roiClause(draft)
  const rule = previous?.match(/Take Profit de ([\d.,]+)% de ROI bruto sobre a margem inicial da posição pelo preço (LAST|MARK)/)
  const [value, setValue] = useState(rule?.[1] ?? '')
  const [basis, setBasis] = useState(rule?.[2] ?? 'LAST')
  const [mode, setMode] = useState(!previous || previous.includes('Para T8') ? 'mixed'
    : previous.includes('sem saída temporal') ? 'only' : 'both')
  const limit = Number(value.replace(',', '.'))
  const valid = /^\d+(?:[.,]\d+)?$/.test(value) && Number.isFinite(limit) && limit > 0
  const updated = withRoiExit(draft, value, basis, mode)
  return <>
    <div className="research-paper-fields">
      <label>ROI bruto (%)<input inputMode="decimal" placeholder="Ex. 15" aria-invalid={!!value && !valid}
        value={value} onChange={e => setValue(e.target.value)} /></label>
      <label>Gatilho<select value={basis} onChange={e => setBasis(e.target.value)}>
        <option>LAST</option><option>MARK</option>
      </select></label>
      <label>Saída<select value={mode} onChange={e => setMode(e.target.value)}>
        <option value="mixed">T8 + TP · T16 temporal</option>
        <option value="both">TP ou prazo</option>
        <option value="only">TP sem prazo</option>
      </select></label>
    </div>
    {!!value && !valid && <small role="status">Informe uma porcentagem maior que zero.</small>}
    <small>ROI sobre a margem inicial. A saída é total e a mercado. O preço de execução pode diferir do gatilho. Live exige autorização separada.</small>
    <div className="research-editor-buttons">
      <button type="button" className="st-action" disabled={!valid || updated === draft}
        onClick={() => apply(updated)}>Aplicar ao texto</button>
      {previous && <button type="button" className="worker-link"
        onClick={() => apply(withRoiExit(draft, '', basis, mode))}>Remover do texto</button>}
    </div>
  </>
}
