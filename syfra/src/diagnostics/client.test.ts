import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

class MemoryStorage {
  values = new Map<string, string>()
  get length() {
    return this.values.size
  }
  key(index: number) {
    return [...this.values.keys()][index] ?? null
  }
  getItem(key: string) {
    return this.values.get(key) ?? null
  }
  setItem(key: string, value: string) {
    this.values.set(key, value)
  }
  removeItem(key: string) {
    this.values.delete(key)
  }
}

const prefix = 'syfra.diagnostics.client.v1.'
let browser: EventTarget & { localStorage: MemoryStorage }
const cleanup: (() => void)[] = []

async function install() {
  vi.resetModules()
  const journal = await import('./client')
  cleanup.push(journal.installClientDiagnostics())
  return journal
}

beforeEach(() => {
  browser = Object.assign(new EventTarget(), { localStorage: new MemoryStorage() })
  vi.stubGlobal('window', browser)
})

afterEach(() => {
  for (const remove of cleanup.splice(0)) remove()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('local diagnostics', () => {
  it('counts explicit retries, keeps an allowlisted reason and discards request data', async () => {
    const journal = await install()
    journal.recordClientDiagnostic('account_connect', Error('invalid API key: PRIVATE-123'))
    journal.recordClientDiagnostic('account_connect', Error('invalid API key: SECRET-456'))
    journal.recordClientDiagnostic('research_submission', 'private strategy text', 409)
    expect(journal.getClientDiagnostics()).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          code: 'account_connect',
          count: 2,
          message: expect.stringContaining('credentials'),
        }),
        expect.objectContaining({
          code: 'research_submission',
          message: expect.stringContaining('HTTP 409'),
        }),
      ]),
    )
    const saved = JSON.stringify([...browser.localStorage.values])
    expect(saved).not.toMatch(/PRIVATE-123|SECRET-456|private strategy text/)
    expect(journal.getClientDiagnostics()).toHaveLength(2)
  })

  it('records a polling incident once across reloads, then records a new occurrence after recovery', async () => {
    const first = await install()
    const concurrentTab = await install()
    first.setDiagnosticCondition('paper_portfolio', Error())
    first.setDiagnosticCondition('paper_portfolio', Error())
    concurrentTab.setDiagnosticCondition('paper_portfolio', Error())
    const otherTab = await install()
    otherTab.setDiagnosticCondition('paper_portfolio', Error())
    expect(otherTab.getClientDiagnostics()).toHaveLength(1)
    otherTab.setDiagnosticCondition('paper_portfolio', null)
    otherTab.setDiagnosticCondition('paper_portfolio', Error())
    expect(otherTab.getClientDiagnostics()).toHaveLength(2)
    expect(otherTab.getClientDiagnostics().every((row) => row.count === 1)).toBe(true)
  })

  it('retains the controller’s verified supervisor heartbeat reason across reloads', async () => {
    const first = await install()
    first.setDiagnosticCondition('worker_supervisor', 'Supervisor heartbeat unavailable.')
    const reloaded = await install()
    expect(reloaded.getClientDiagnostics()[0].message).toContain('Supervisor heartbeat unavailable.')
  })

  it('keeps a paper read incident until an actual wallet read recovers it', async () => {
    const journal = await install()
    const { reportExecutionRead } = await import('../execution/useExecution')
    const failed = { live: null, paper: null, paperError: 'Paper wallet database remained busy after retry.' }
    const liveOnly = { live: null, paper: null }
    reportExecutionRead(failed, true)
    reportExecutionRead(liveOnly, false)
    reportExecutionRead(failed, true)
    expect(journal.getClientDiagnostics()).toHaveLength(1)
    expect(journal.getClientDiagnostics()[0].message).toContain(failed.paperError)
    reportExecutionRead({ live: null, paper: { revision: 1, activeWalletId: 'default', wallets: [] } }, true)
    reportExecutionRead(failed, true)
    expect(journal.getClientDiagnostics()).toHaveLength(2)
    const reloaded = await install()
    expect(reloaded.getClientDiagnostics().every((entry) => entry.message.includes(failed.paperError))).toBe(true)
  })

  it('retains errors from other tabs and rejects malformed or sensitive persisted records', async () => {
    const first = await install()
    const second = await install()
    first.recordClientDiagnostic('worker_declined', 409)
    second.recordClientDiagnostic('worker_declined', 403)
    const storage = browser.localStorage
    const key = prefix + crypto.randomUUID()
    storage.setItem(
      key,
      JSON.stringify({ kind: 'runtime_error', reason: 'private', time: 1, count: 2 }),
    )
    storage.setItem(prefix + crypto.randomUUID(), '{broken')
    const reloaded = await install()
    expect(reloaded.getClientDiagnostics()).toHaveLength(2)
    expect(reloaded.getClientDiagnostics().map((e) => e.message)).toEqual(
      expect.arrayContaining([expect.stringContaining('403'), expect.stringContaining('409')]),
    )
    const firstKey = [...storage.values.keys()][0]
    const notify = vi.fn()
    const stop = reloaded.subscribeClientDiagnostics(notify)
    browser.dispatchEvent(Object.assign(new Event('storage'), { key: firstKey, newValue: null }))
    expect(reloaded.getClientDiagnostics()).toHaveLength(1)
    expect(notify).toHaveBeenCalledOnce()
    stop()
  })

  it('bounds history while preserving unrelated application storage', async () => {
    const journal = await install()
    browser.localStorage.setItem('syfra.workspace.v1', 'retained')
    for (let i = 0; i < 205; i++) {
      journal.setDiagnosticCondition('execution_status', 503)
      journal.setDiagnosticCondition('execution_status', null)
    }
    expect(journal.getClientDiagnostics()).toHaveLength(200)
    expect(
      [...browser.localStorage.values.keys()].filter((key) => key.startsWith(prefix)),
    ).toHaveLength(200)
    expect(browser.localStorage.getItem('syfra.workspace.v1')).toBe('retained')
  })

  it('continues recording and deduplicating when storage writes fail', async () => {
    const journal = await install()
    vi.spyOn(browser.localStorage, 'setItem').mockImplementation(() => {
      throw Error('quota')
    })
    journal.setDiagnosticCondition('live_status', true)
    journal.setDiagnosticCondition('live_status', true)
    expect(journal.getClientDiagnostics()).toHaveLength(1)
    journal.setDiagnosticCondition('live_status', null)
    journal.setDiagnosticCondition('live_status', true)
    expect(journal.getClientDiagnostics()).toHaveLength(2)
  })

  it('reports runtime failures and ignores aborted rejections without recording arbitrary messages', async () => {
    class BrowserError extends Event {
      constructor(readonly error: Error) {
        super('error')
      }
    }
    vi.stubGlobal('ErrorEvent', BrowserError)
    const journal = await install()
    browser.dispatchEvent(new BrowserError(new TypeError('private value')))
    const rejected = (reason: unknown) =>
      browser.dispatchEvent(Object.assign(new Event('unhandledrejection'), { reason }))
    rejected(new Error('research body'))
    rejected(new DOMException('cancel', 'AbortError'))
    expect(journal.getClientDiagnostics()).toHaveLength(2)
    expect(JSON.stringify(journal.getClientDiagnostics())).not.toMatch(
      /private value|research body|cancel/,
    )
    cleanup.pop()!()
    rejected(new SyntaxError())
    expect(journal.getClientDiagnostics()).toHaveLength(2)
  })
})
