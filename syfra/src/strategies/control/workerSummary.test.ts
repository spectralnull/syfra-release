import { describe, expect, it } from 'vitest'
import { isWorkerControl, type WorkerControl } from './contract'
import { researchWorkersStarted, workerSummary } from './workerSummary'
import { mssPreset } from '../../research/contract'

const paused: WorkerControl = {
  available: true,
  campaignId: null,
  revision: 3,
  intent: 'pause',
  lastCommand: null,
  factory: { state: 'paused', appliedRevision: 3 },
  executor: { state: 'waiting_approval', appliedRevision: 3 },
  admission: { state: 'blocked', appliedRevision: 3 },
}

describe('confirmed worker state', () => {
  it('confirms a drained Factory and a waiting executor that acknowledged blocked entries', () => {
    expect(workerSummary(paused)).toBe('Pausa confirmada')
    expect(workerSummary({ ...paused, factory: { state: 'completed' } })).toBe('Pausa confirmada')
    expect(workerSummary({ ...paused, executor: { state: 'degraded', appliedRevision: 3 } })).toBe(
      'Pausa confirmada · Paper degradado',
    )
  })
  it('keeps the pause pending until a live executor and both components acknowledge it', () => {
    for (const change of [
      { executor: { state: 'stale', appliedRevision: 3 } },
      { executor: { state: 'waiting_approval', appliedRevision: 2 } },
      { factory: { state: 'paused', appliedRevision: 2 } },
      { admission: { state: 'blocked', appliedRevision: 2 } },
      { admission: { state: 'pausing', appliedRevision: 3 } },
    ])
      expect(workerSummary({ ...paused, ...change })).toBe('Pausando…')
  })
  it('distinguishes active, warming and degraded paper after completed research', () => {
    const complete: WorkerControl = {
      ...paused,
      intent: 'start',
      factory: { state: 'completed' },
      admission: { state: 'accepting', appliedRevision: 3 },
    }
    expect(workerSummary(complete)).toBe('Pesquisa concluída · Paper ativo')
    expect(
      workerSummary({ ...complete, admission: { state: 'warming', appliedRevision: 3 } }),
    ).toBe('Pesquisa concluída · preparando Paper')
    expect(
      workerSummary({ ...complete, executor: { state: 'degraded', appliedRevision: 3 } }),
    ).toBe('Pesquisa concluída · Paper degradado')
    expect(
      workerSummary({ ...complete, executor: { state: 'stale', appliedRevision: 3 } }),
    ).not.toContain('ativo')
  })
  it('recognizes the published signal-only profile and waits for the monitor to acknowledge a pause', () => {
    const signals: WorkerControl = {
      ...paused,
      researchProfile: { oosDays: 60 },
      paperEntries: false,
      admission: { state: 'signals_only', appliedRevision: 3 },
    }
    expect(isWorkerControl(signals)).toBe(true)
    expect(isWorkerControl(paused)).toBe(true)
    expect(isWorkerControl({ ...signals, paperEntries: 'false' })).toBe(false)
    expect(isWorkerControl({ ...signals, researchProfile: { oosDays: -1 } })).toBe(false)
    expect(workerSummary(signals)).toBe('Factory pausado · apenas sinais')
    expect(
      workerSummary({ ...signals, admission: { state: 'signals_only', appliedRevision: 2 } }),
    ).toBe('Pausando…')
    expect(
      workerSummary({ ...signals, intent: 'start', factory: { state: 'completed' } }),
    ).toBe('Pesquisa concluída · apenas sinais')
    expect(
      workerSummary({ ...signals, intent: 'start', factory: { state: 'completed' } }, true),
    ).toBe('Pesquisa concluída · Monitor ativo')
  })
  it('uses the observed admission state for a Paper MSS legacy campaign', () => {
    const signals: WorkerControl = { ...paused, researchProfile: { preset: mssPreset }, paperEntries: true, intent: 'start',
      factory: { state: 'completed' }, admission: { state: 'signals_only', appliedRevision: 3 } }
    expect(researchWorkersStarted(signals)).toBe(true)
    expect(workerSummary(signals)).toBe('Pesquisa concluída · apenas sinais')
    const simulation = { ...signals, admission: { state: 'accepting', appliedRevision: 3 } }
    expect(researchWorkersStarted(simulation)).toBe(true)
    expect(workerSummary(simulation)).toBe('Pesquisa concluída · Paper ativo')
  })
})

it('distinguishes a requested Monitor pause, a drained campaign and a failed reset', () => {
  const both = { ...paused, monitorPaused: true, paperEntries: false }
  expect(workerSummary(both, true)).toBe('Factory e Monitor pausados')
  expect(workerSummary({ ...both, intent: 'start', admission: { state: 'accepting' } }))
    .toBe('Pausa do Monitor solicitada')
  expect(workerSummary({ ...paused, factory: { state: 'error' }, lastCommand: {
    action: 'reset', requestId: 'reset', revision: 3, requestedAt: '',
  } })).toBe('Falha na campanha')
})
