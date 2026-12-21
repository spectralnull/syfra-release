import { beforeEach, describe, expect, it, vi } from 'vitest'
import { setDiagnosticCondition } from '../../diagnostics/client'
import { confirmedByWorkerReceipt, reportWorkerRead } from './useWorkerControl'
import type { WorkerCommand, WorkerControl } from './contract'

vi.mock('../../diagnostics/client', () => ({ setDiagnosticCondition: vi.fn() }))

describe('worker status diagnostics', () => {
  beforeEach(() => vi.clearAllMocks())

  it('distinguishes an interrupted GET from HTTP and response format errors', () => {
    reportWorkerRead({ failure: new TypeError('Failed to fetch') })
    expect(setDiagnosticCondition).toHaveBeenCalledExactlyOnceWith('worker_transport', true)
    reportWorkerRead({ httpStatus: 503, failure: Error('timed out') })
    expect(setDiagnosticCondition).toHaveBeenCalledWith('worker_transport', null)
    expect(setDiagnosticCondition).toHaveBeenLastCalledWith('worker_status', 503)
    const invalid = Error('Invalid worker controller response.')
    reportWorkerRead({ httpStatus: 200, failure: invalid })
    expect(setDiagnosticCondition).toHaveBeenLastCalledWith('worker_status', invalid)
  })

  it('records a supervisor error from a readable controller and resolves it only with a healthy read', () => {
    const error = 'Supervisor heartbeat unavailable.'
    reportWorkerRead({ status: { available: true, error } })
    expect(setDiagnosticCondition).toHaveBeenCalledWith('worker_status', null)
    expect(setDiagnosticCondition).toHaveBeenLastCalledWith('worker_supervisor', error)
    vi.clearAllMocks()
    reportWorkerRead({ status: { available: false, error: 'Manager unavailable' } })
    expect(setDiagnosticCondition).toHaveBeenLastCalledWith('worker_status', 'Manager unavailable')
    expect(setDiagnosticCondition).not.toHaveBeenCalledWith('worker_supervisor', null)
    reportWorkerRead({ status: { available: true } })
    expect(setDiagnosticCondition).toHaveBeenLastCalledWith('worker_supervisor', null)
  })
})

it('keeps a partially delivered live start retryable after the AlgoMaker receipt arrives', () => {
  const command = { action: 'start', requestId: 'request', expectedRevision: 6 } as const
  const status: WorkerControl = {
    available: true,
    revision: 7,
    campaignId: 'campaign',
    intent: 'start',
    lastCommand: { ...command, revision: 7, requestedAt: '2026-11-29T12:00:00Z' },
    factory: { state: 'completed' },
    executor: { state: 'running' },
    admission: { state: 'signals_only' },
  }
  const live: WorkerCommand = {
    ...command,
    executionTarget: { venue: 'bingx', environment: 'mainnet', accountId: 'primary' },
  }
  expect(confirmedByWorkerReceipt(live, status)).toBe(false)
  expect(confirmedByWorkerReceipt(command, status)).toBe(true)
  expect(confirmedByWorkerReceipt({ ...command, action: 'reset' }, status)).toBe(false)
  expect(confirmedByWorkerReceipt({ ...command, expectedRevision: 5 }, status)).toBe(false)
  expect(confirmedByWorkerReceipt({ ...command, requestId: 'another' }, status)).toBe(false)
})
