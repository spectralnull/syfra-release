// Bundle shared HTTP contracts without starting a worker or reading a production state directory.
import { accountBridge } from '@syfra/account/bridge'
import { executionMiddleware } from '@syfra/execution/bridge'
import { diagnosticMiddleware } from '@syfra/diagnostics/bridge'
import { researchMiddleware } from '@syfra/research/server'
import { databankMiddleware } from '@syfra/research/databankServer'
import { controlRequest } from '@syfra/strategies/control/server'
import { campaignScope } from '@syfra/strategies/data/runtimeScope'
import { signalListQuery } from '@syfra/flow/signals/server'
export { signalListQuery, signalDetailQuery, createSignalTapeReader } from '@syfra/flow/signals/server'
export { localRequestAllowed } from '@syfra/server/loopback'

export const status = Object.freeze({
  product: 'syfra-windows',
  mode: 'observation',
  tradingEnabled: false,
  factory: 'unavailable',
  monitor: 'unavailable',
  executor: 'unavailable',
  reason: 'Terminal em observação. Use Abrir 3:flow no syfra.exe para acompanhar a carteira ou a conta selecionada.',
})

export function createBridges() {
  const unavailable = async () => ({ status: 503, body: { error: status.reason } })
  const stack = []
  accountBridge().configurePreviewServer({ middlewares: { use: (handler) => stack.push(handler) } })
  stack.push(
    executionMiddleware(async () => { throw Error(status.reason) }, async () => false),
    diagnosticMiddleware(async () => ({
      entries: [],
      unavailableSources: ['Factory', 'Monitor', 'Executor'],
    })),
    databankMiddleware(async () => ({ status: 503, payload: Buffer.from(JSON.stringify({ error: status.reason })) })),
    researchMiddleware(unavailable),
    async (req, res, next) => {
      const url = new URL(req.url, 'http://127.0.0.1')
      const path = url.pathname
      if (!path.startsWith('/api/strategies/')) return next()
      if (!campaignScope(req.headers['x-syfra-campaign-scope'])) {
        res.statusCode = 400
        return res.end(JSON.stringify({ error: 'Conta ou ambiente de campanha inválido.' }))
      }
      if (path === '/api/strategies/control' || path === '/api/strategies/period') {
        return controlRequest(req, res, async () => ({ status: 200, body: { available: false, error: status.reason } }),
          path === '/api/strategies/period')
      }
      if (['status', 'replay', 'portfolio'].some(suffix => path === '/api/strategies/' + suffix)) {
        return res.end(JSON.stringify({ unavailable: true, error: status.reason }))
      }
      if (path === '/api/strategies/signals') {
        if (!signalListQuery(url.searchParams)) {
          res.statusCode = 400
          return res.end(JSON.stringify({ error: 'Consulta de sinais inválida.' }))
        }
        return res.end(JSON.stringify({ status: 'unavailable', campaignId: null, heartbeatAt: null,
          events: [], nextCursor: null }))
      }
      if (path === '/api/strategies/signals/detail') {
        res.statusCode = 503
        return res.end(JSON.stringify({ error: status.reason }))
      }
      return next()
    },
  )
  return async (req, res, missing) => {
    let index = 0
    const next = () => index < stack.length ? stack[index++](req, res, next) : missing()
    await next()
  }
}
