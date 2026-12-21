export interface RoiTarget {
  roiPct: string
  initialMargin: string
  entryPrice: string
  targetPrice: string
  grossTargetUsdt: string
  leverage: string
  protection: string
  triggerPrice: string
  state: string
  orderState?: string | null
  currentRoiPct?: string
  distancePct?: string
  estimatedNetUsdt?: string | null
  reason?: string | null
}

function rounded(value?: string | null) {
  return value != null && Number.isFinite(Number(value)) ? Number(value).toFixed(4) : '—'
}

export function RoiDetails({ goal, due, closed }: { goal: RoiTarget; due?: number | null; closed?: boolean }) {
  return <div aria-label="Take Profit por ROI">
    <div>TP {goal.triggerPrice.toUpperCase()} · {goal.targetPrice} USDT · {goal.roiPct}% ROI bruto ·{' '}
      {goal.protection === 'native' ? 'Nativo' : 'Paper local'} · {goal.state} {goal.orderState ?? ''}</div>
    <div>Entrada {goal.entryPrice} · Margem inicial {rounded(goal.initialMargin)} USDT · {goal.leverage}×</div>
    <div>Lucro alvo {rounded(goal.grossTargetUsdt)} USDT · Líquido estimado {rounded(goal.estimatedNetUsdt)} USDT</div>
    {goal.currentRoiPct != null && <div>ROI no MARK {rounded(goal.currentRoiPct)}% · Distância {rounded(goal.distancePct)}%</div>}
    {!closed && due != null && <div>Prazo {new Date(due).toISOString()} · {Math.max(0, Math.ceil((due - Date.now()) / 1000))} s</div>}
    {goal.reason && <div>Saída · {goal.reason}</div>}
  </div>
}
