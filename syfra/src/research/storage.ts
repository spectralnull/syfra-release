import { campaignScope } from './campaignScope'
import { requestTarget } from './target'
import { isSubmission, restoreTicket, validRequestId, type ResearchTicket } from './session'
import type { ResearchSubmission } from './contract'

export const tabRequestKey = 'syfra.research-request.v1'
const scopedKey = (key: string, scope?: string) => scope ? key + ':' + scope : key
export const researchTabKey = (scope?: string) => scopedKey(tabRequestKey, scope)
const latestKey = (scope?: string) => scopedKey('syfra.last-research.v1', scope)
const pendingPrefix = (id: string, scope?: string) => scopedKey('syfra.pending-research', scope) + '.' + id + '.'
const pendingKey = (op: ResearchSubmission, scope?: string) => pendingPrefix(op.requestId, scope) + (op.version ?? 0)

export function storeResearchTicket(tab: Storage, key: string, ticket: ResearchTicket) {
  try {
    tab.setItem(key, JSON.stringify(ticket))
  } catch (error) {
    const record = ticket.record
    if (!record?.stockStudies && !(record?.profile?.intent === 'start_research_and_paper' && record.profile.stockUniverse))
      throw error
    // Full catalogs can exceed tab storage. Keep the exact submission and
    // confirmation state so reopening requests the record by ID via GET.
    tab.setItem(key, JSON.stringify({ ...ticket, record: null }))
  }
}

export function rememberPost(storage: Storage, op: ResearchSubmission, newRequest: boolean, scope?: string) {
  const key = pendingKey(op, scope)
  const before = storage.getItem(key)
  const selection = latestKey(scope)
  const oldSelection = storage.getItem(selection)
  const pending = JSON.stringify(op)
  storage.setItem(key, pending)
  // Only a new operator request selects the global pointer. Background reads in
  // other tabs may complete in any order without changing which request reopens.
  const nextSelection = JSON.stringify([op.requestId, op.expectedRevision, op.saved])
  if (newRequest) storage.setItem(selection, nextSelection)
  // A CPU prompt is a definitive pre-dispatch response. Restore the previous
  // selection without rolling back a newer request in another tab.
  return () => {
    if (storage.getItem(key) === pending) {
      if (before === null) storage.removeItem(key)
      else storage.setItem(key, before)
    }
    if (newRequest && storage.getItem(selection) === nextSelection) {
      if (oldSelection === null) storage.removeItem(selection)
      else storage.setItem(selection, oldSelection)
    }
  }
}

export function confirmPost(storage: Storage, op: ResearchSubmission, scope?: string) {
  storage.removeItem(pendingKey(op, scope))
}

function latest(storage: Storage, scope?: string): { id: string; revision?: number; saved?: ResearchSubmission['saved'] } | null {
  const raw = storage.getItem(latestKey(scope))
  if (validRequestId(raw)) return { id: raw }
  try {
    const pair = JSON.parse(raw ?? 'null')
    if (Array.isArray(pair) && validRequestId(pair[0]) && Number.isSafeInteger(pair[1]) && pair[1] >= 0)
      return { id: pair[0], revision: pair[1], ...(validRequestId(pair[2]?.sourceId) &&
        validRequestId(pair[2]?.resetId) && { saved: pair[2] }) }
  } catch { /* Invalid saved pointer. */ }
  return null
}

export function forgetResearch(tab: Storage, persistent: Storage, id: string, scope?: string) {
  if (scope) {
    const legacy = restoreResearch(tab, persistent)
    const target = requestTarget(legacy?.record, legacy?.submission.target)
    if (legacy?.submission.requestId === id && target && campaignScope(target) === scope)
      forgetResearch(tab, persistent, id)
  }
  if (restoreTicket(tab.getItem(researchTabKey(scope)))?.submission.requestId === id)
    tab.removeItem(researchTabKey(scope))
  if (latest(persistent, scope)?.id === id) persistent.removeItem(latestKey(scope))
  for (let i = persistent.length - 1; i >= 0; i--) {
    const key = persistent.key(i)
    if (key?.startsWith(pendingPrefix(id, scope))) persistent.removeItem(key)
  }
}

export function restoreResearch(tab: Storage, persistent: Storage, scope?: string): ResearchTicket | null {
  const current = restoreTicket(tab.getItem(researchTabKey(scope)))
  if (current) return current
  const saved = latest(persistent, scope)
  if (!saved) {
    if (!scope) return null
    const legacy = restoreResearch(tab, persistent)
    const target = requestTarget(legacy?.record, legacy?.submission.target)
    return legacy && target && campaignScope(target) === scope ? legacy : null
  }
  const { id, revision } = saved
  let newest: ResearchSubmission | null = null
  for (let i = 0; i < persistent.length; i++) {
    const key = persistent.key(i)
    if (!key?.startsWith(pendingPrefix(id, scope))) continue
    try {
      const op: unknown = JSON.parse(persistent.getItem(key) ?? 'null')
      if (
        isSubmission(op) &&
        op.requestId === id &&
        (!newest || (op.version ?? 0) > (newest.version ?? 0))
      )
        newest = op
    } catch {
      /* A corrupt local envelope cannot dispatch a request. */
    }
  }
  return newest
    ? { submission: newest, record: null, unconfirmed: true }
    : { submission: { requestId: id, text: '', expectedRevision: revision, saved: saved.saved }, record: null, unconfirmed: false }
}
