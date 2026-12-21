import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { mssPreset } from '../../research/contract'
import type { WorkerControls } from '../../research/useResearch'
import { isWorkerCommand } from './contract'
import { MonitorControls } from './MonitorControls'
import { describeBingxProtection, isMonitorExecution, type MonitorExecution } from './monitorMethods'

const execution = {
  entry: { mode: 'market' },
  exit: { mode: 'chase_continuous', expirySeconds: 15, maxAttempts: 3 },
  protection: { stop: { mode: 'roi', multiple: 25 }, target: { mode: 'roi', multiple: 50 } },
} satisfies MonitorExecution

describe('BingX Monitor protection', () => {
  it('carries distinct stop and target thresholds alongside the selected order methods', () => {
    const command = { action: 'configure-monitor', expectedRevision: 2,
      requestId: '53c01c8c-00af-4d63-a734-b58513057618', campaignId: 'campaign', monitorExecution: execution }
    expect(isWorkerCommand(command)).toBe(true)
    expect(isWorkerCommand({ ...command, paperWalletId: 'paper-a' })).toBe(false)
    expect(describeBingxProtection(execution.protection)).toBe('Stop · −25% ROI / Alvo · +50% ROI')
    expect(isMonitorExecution({ ...execution, protection: {
      stop: { mode: 'atr', multiple: 1.5 }, target: { mode: 'rr', multiple: 3 },
    } })).toBe(true)
    const rrStop = {
      stop: { mode: 'rr', multiple: 3 }, target: { mode: 'atr', multiple: 1.5 },
    } satisfies MonitorExecution['protection']
    expect(isMonitorExecution({ ...execution, protection: rrStop })).toBe(true)
    expect(describeBingxProtection(rrStop)).toBe('Stop · distância do alvo ÷ 3 / Alvo · 1,5× ATR14')
    expect(isMonitorExecution({ entry: execution.entry, exit: execution.exit })).toBe(true)
  })

  it('preserves FOK per leg without accepting Chase parameters or a Paper destination', () => {
    const methods = { entry: { mode: 'fok' }, exit: { mode: 'fok' } }
    const command = { action: 'configure-monitor', expectedRevision: 2,
      requestId: '53c01c8c-00af-4d63-a734-b58513057618', campaignId: 'campaign', monitorExecution: methods }
    expect(isWorkerCommand(command)).toBe(true)
    expect(isWorkerCommand({ ...command, paperWalletId: 'paper-a' })).toBe(false)
    expect(isMonitorExecution({ ...methods, exit: { mode: 'fok', expirySeconds: 1 } })).toBe(false)
  })

  it('rejects incomplete or ambiguous protection settings', () => {
    for (const stop of [{ mode: 'sweep', multiple: 1 }, { mode: 'atr', multiple: 0 },
      { mode: 'roi', multiple: -25 }, { mode: 'rr' }, { mode: 'roi', multiple: Infinity }]) {
      expect(isMonitorExecution({ ...execution, protection: { ...execution.protection, stop } })).toBe(false)
    }
    expect(isMonitorExecution({ ...execution, protection: { ...execution.protection, target: { mode: 'atr' } } })).toBe(false)
    expect(isMonitorExecution({ ...execution, protection: {
      stop: { mode: 'rr', multiple: 3 }, target: { mode: 'rr', multiple: 3 },
    } })).toBe(false)
    expect(isMonitorExecution({ ...execution, protection: null })).toBe(false)
  })

  it('blocks resume when the executor lost support for the saved FOK leg', () => {
    const workers = { status: {
      available: true, campaignId: 'campaign', monitorControlSupported: true, monitorPaused: true,
      monitorExecution: { entry: { mode: 'market' }, exit: { mode: 'fok' } }, liveService: { state: 'active' },
    } } as WorkerControls
    const html = renderToStaticMarkup(createElement(MonitorControls, { workers, disabled: false, target: { venue: 'bingx', accountId: 'sim' } }))
    expect(html).toMatch(/disabled=""[^>]*><svg[^]*?Retomar Monitor/)
    expect(html).toContain('reconhecer Limit FOK')
  })

  it('keeps a campaign paused while its saved protection lacks executor support', () => {
    function render(paused: boolean, bingxProtection: boolean) {
      const workers = { status: {
        available: true, campaignId: 'campaign', monitorControlSupported: true, monitorPaused: paused,
        monitorExecution: execution, liveService: { state: 'active', bingxProtection },
      } } as WorkerControls
      return renderToStaticMarkup(createElement(MonitorControls, { workers, disabled: false, target: { venue: 'bingx', accountId: 'sim' } }))
    }
    const unsupported = render(true, false)
    expect(unsupported).toMatch(/disabled=""[^>]*><svg[^]*?Retomar Monitor/)
    expect(unsupported).toContain('Aguarde o executor da BingX reconhecer a proteção salva')
    expect(render(true, true)).toMatch(/<button class="st-action"><svg[^]*?Retomar Monitor/)
    expect(render(false, false)).toMatch(/<button class="st-action"><svg[^]*?Pausar Monitor/)
  })
})

it('identifies the activation step only for the paused MSS campaign on its Paper wallet', () => {
  const status = { available: true, campaignId: 'campaign', monitorPaused: true, monitorControlSupported: true,
    mssPaperExecution: false, paperWalletId: 'paper-a', researchProfile: { preset: mssPreset } }
  const message = 'Ao salvar os métodos e retomar, o Monitor simula novas ordens MSS na carteira paper-a.'
  const render = (workerStatus: typeof status, selectedWallet?: string) => renderToStaticMarkup(createElement(MonitorControls, {
    workers: { status: workerStatus } as WorkerControls, disabled: false,
    target: selectedWallet ? { venue: 'paper', accountId: selectedWallet } : { venue: 'bingx', accountId: 'sim' },
  }))
  expect(render(status, 'paper-a')).toContain(message)
  expect(render(status, 'other-wallet')).not.toContain(message)
  expect(render(status)).not.toContain(message)
  expect(render({ ...status, mssPaperExecution: true }, 'paper-a')).not.toContain(message)
})
