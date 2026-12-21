import { describe, expect, it } from 'vitest'
import { applyRecord } from './session'
import { confirmPost, forgetResearch, rememberPost, restoreResearch, tabRequestKey } from './storage'

function storage(): Storage {
  const items = new Map<string, string>()
  return {
    get length() {
      return items.size
    },
    clear: () => items.clear(),
    key: (i) => [...items.keys()][i] ?? null,
    getItem: (key) => items.get(key) ?? null,
    setItem: (k, v) => {
      items.set(k, v)
    },
    removeItem: (k) => {
      items.delete(k)
    },
  }
}
const a = { requestId: '9ae01259-d731-4c07-aa57-167e2eb9a371', expectedRevision: 3, text: 'Tese A' }
const b = { requestId: 'c5039161-d78d-4575-9823-c6579b2f6d65', expectedRevision: 3, text: 'Tese B' }

describe('reopening the research console', () => {
  it('recovers an uncertain POST exactly and keeps the latest UUID when a different tab confirms an older request', () => {
    const persistent = storage(),
      reopened = storage(),
      original = storage()
    rememberPost(persistent, a, true)
    original.setItem(tabRequestKey, JSON.stringify(restoreResearch(reopened, persistent)))
    rememberPost(persistent, b, true)
    confirmPost(persistent, b)
    confirmPost(persistent, a)
    expect(persistent.length).toBe(1)
    expect(restoreResearch(original, persistent)?.submission).toEqual(a)
    const known = restoreResearch(reopened, persistent)!
    const restored = applyRecord(
      known,
      { requestId: b.requestId, text: b.text, status: 'clarification', version: 1 },
      false,
    )
    expect(restored.submission).toEqual(b)
    const reply = { ...b, version: 1, answer: 'Utilize os pivôs de preço.' }
    rememberPost(persistent, reply, false)
    confirmPost(persistent, b)
    expect(restoreResearch(reopened, persistent)?.submission).toEqual(reply)
  })
  it('keeps acknowledgements, the latest receipt and pending submits scoped to one account', () => {
    const tab = storage(), persistent = storage()
    const bybit = 'bybit/mainnet/a', bingx = 'bingx/mainnet/b'
    rememberPost(persistent, a, true, bybit)
    rememberPost(persistent, b, true, bingx)
    const undo = rememberPost(persistent, b, true, bybit)
    undo()
    expect(restoreResearch(tab, persistent, bybit)?.submission).toEqual(a)
    expect(restoreResearch(tab, persistent, bingx)?.submission).toEqual(b)
    forgetResearch(tab, persistent, a.requestId, bybit)
    expect(restoreResearch(tab, persistent, bybit)).toBeNull()
    expect(restoreResearch(tab, persistent, bingx)?.submission).toEqual(b)
  })
  it('only recovers an identifiable legacy ticket in its matching account', () => {
    const tab = storage(), persistent = storage()
    const bybit = 'bybit/mainnet/a', bingx = 'bingx/mainnet/a'
    const submission = { ...a, target: { venue: 'bybit', environment: 'mainnet', accountId: 'a' } } as const
    rememberPost(persistent, submission, true)
    expect(restoreResearch(tab, persistent, bybit)?.submission).toEqual(submission)
    expect(restoreResearch(tab, persistent, bingx)).toBeNull()
    expect(restoreResearch(tab, persistent, 'paper')).toBeNull()
    forgetResearch(tab, persistent, a.requestId, bingx)
    expect(restoreResearch(tab, persistent, bybit)?.submission).toEqual(submission)
    forgetResearch(tab, persistent, a.requestId, bybit)
    expect(restoreResearch(tab, persistent, bybit)).toBeNull()
  })
  it('clears retries for the preceding research without losing a newer selection in another tab', () => {
    const tab = storage(), persistent = storage()
    rememberPost(persistent, a, true)
    tab.setItem(tabRequestKey, JSON.stringify(restoreResearch(tab, persistent)))
    rememberPost(persistent, { ...a, version: 2 }, false)
    rememberPost(persistent, { ...b, expectedRevision: 5 }, true)
    forgetResearch(tab, persistent, a.requestId)
    expect(tab.length).toBe(0)
    expect(restoreResearch(tab, persistent)?.submission).toEqual({ ...b, expectedRevision: 5 })
    expect(persistent.length).toBe(2)
    forgetResearch(tab, persistent, b.requestId)
    expect(restoreResearch(tab, persistent)).toBeNull()
  })
})
