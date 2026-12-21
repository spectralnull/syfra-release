import type { LimitValidity } from './contracts'

export const validityText = {
  GTC: 'Até executar ou cancelar',
  IOC: 'Executa de imediato e cancela o saldo',
  FOK: 'Executa tudo de imediato ou cancela tudo',
} as const

export function ValidityField({ value, onChange, fok }: {
  value: LimitValidity; onChange: (value: LimitValidity) => void; fok: boolean
}) {
  return <label>Time in Force
    <select value={value} onChange={event => onChange(event.target.value as LimitValidity)}>
      {(['GTC', 'IOC', 'FOK'] as const).map(tif => (tif !== 'FOK' || fok) &&
        <option key={tif} value={tif}>{tif} · {validityText[tif]}</option>)}
    </select>
  </label>
}

export function OrderFields({ type, setType, validity, setValidity, closing = false }: {
  type: 'market' | 'limit'; setType: (type: 'market' | 'limit') => void
  validity: LimitValidity; setValidity: (value: LimitValidity) => void; closing?: boolean
}) {
  return <>
    <label>Order Type
      <select aria-label={closing ? 'Tipo de fechamento' : 'Tipo de entrada'} value={type}
        onChange={event => setType(event.target.value === 'market' ? 'market' : 'limit')}>
        <option value="market">Market · a mercado</option>
        <option value="limit">Limit · preço limite</option>
      </select>
    </label>
    {type === 'limit' && <ValidityField value={validity} onChange={setValidity} fok />}
    <small className="order-field-note">{type === 'market'
      ? 'Busca execução imediata ao melhor preço disponível. O preço final depende do livro.'
      : 'Executa ao preço indicado ou melhor. ' + validityText[validity] + '.'}
      {type === 'limit' && validity === 'GTC' && ' Para reajustar uma ordem aberta, use Chase em Executions → Orders.'}
    </small>
  </>
}
