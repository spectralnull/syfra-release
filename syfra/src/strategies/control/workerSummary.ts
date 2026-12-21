import type { WorkerControl } from './contract'

export function monitorSignalsOnly(status: Pick<WorkerControl, 'paperEntries' | 'admission'>) {
  return status.paperEntries === false || status.admission.state === 'signals_only'
}

/** The controller owns recovery while its workers are warming up for this revision. */
export function researchWorkersStarted(status: WorkerControl) {
  const { factory, executor, admission, revision } = status
  if (!status.available || status.error || status.intent !== 'start') return false
  if (!['starting', 'running', 'completed'].includes(factory.state)) return false
  if (!['starting', 'warming', 'running', 'waiting_approval', 'degraded'].includes(executor.state))
    return false
  if (status.monitorPaused && admission.state === 'blocked') return true
  if (admission.state === 'warming') return true
  return (
    executor.appliedRevision === revision &&
    admission.appliedRevision === revision &&
    admission.state === (monitorSignalsOnly(status) ? 'signals_only' : 'accepting')
  )
}

export function workerSummary({
  factory,
  executor,
  admission,
  intent,
  revision,
  paperEntries,
  lastCommand,
  monitorPaused,
}: WorkerControl, liveSelected = false) {
  if (factory.state === 'resetting') return 'Encerrando mineração…'
  if (factory.state === 'error' || executor.state === 'error') return 'Falha na campanha'
  if (lastCommand?.action === 'reset') return 'Pronto para nova pesquisa'
  if (monitorPaused && intent !== 'pause')
    return admission.state === 'blocked' ? 'Monitor pausado' : 'Pausa do Monitor solicitada'
  const degraded = executor.state === 'degraded'
  const signalsOnly = monitorSignalsOnly({ paperEntries, admission })
  const monitor = signalsOnly ? 'Monitor' : 'Paper'
  const acknowledged =
    ['running', 'waiting_approval', 'degraded'].includes(executor.state) &&
    executor.appliedRevision === revision &&
    admission.appliedRevision === revision
  if (intent === 'pause') {
    const drained =
      factory.state === 'completed' ||
      (factory.state === 'paused' && factory.appliedRevision === revision)
    if (drained && acknowledged && admission.state === (signalsOnly && !monitorPaused ? 'signals_only' : 'blocked')) {
      if (degraded) return 'Pausa confirmada · ' + monitor + ' degradado'
      if (monitorPaused) return 'Factory e Monitor pausados'
      if (signalsOnly && liveSelected) return 'Factory pausado · Monitor ativo'
      return signalsOnly ? 'Factory pausado · apenas sinais' : 'Pausa confirmada'
    }
    return degraded ? 'Pausando… · ' + monitor + ' degradado' : 'Pausando…'
  }
  if (intent === 'start' && factory.state === 'completed' && acknowledged) {
    if (degraded) return 'Pesquisa concluída · ' + monitor + ' degradado'
    if (signalsOnly && admission.state === 'signals_only')
      return liveSelected ? 'Pesquisa concluída · Monitor ativo' : 'Pesquisa concluída · apenas sinais'
    if (!signalsOnly && admission.state === 'accepting') return 'Pesquisa concluída · Paper ativo'
    if (admission.state === 'warming') return 'Pesquisa concluída · preparando ' + monitor
  }
  if (intent === 'start' && executor.state === 'warming') {
    const name = signalsOnly ? 'Monitor' : 'Monitor Paper'
    return executor.appliedRevision !== revision
      ? `Aguardando ${name} · rev ${revision}`
      : `Aguardando ${name} desta campanha`
  }
  if (degraded) return signalsOnly ? 'Monitor degradado' : 'Paper degradado'
  if (intent === 'start' && (factory.state === 'starting' || executor.state === 'starting'))
    return 'Iniciando…'
  return 'Campanha'
}
