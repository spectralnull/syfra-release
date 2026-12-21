// Server-only Vite middleware. No filesystem paths or original service payloads are sent to the browser.
import { readFile, readdir, stat } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { Connect, Plugin } from 'vite'
import { localRequestAllowed } from '../../server/loopback'
import { powerBlocked, powerMiddleware, powerRunner } from '../../server/power'
import { readSignalDetail, signalDetailQuery, signalListQuery, signalTapeReader } from '../../flow/signals/server'
import { miningEvidence } from '../../research/miningServer'
import { researchMiddleware, researchRunner, type ResearchOptions } from '../../research/server'
import { databankMiddleware, databankPath, databankRunner } from '../../research/databankServer'
import { campaignController, controlRequest, liveServiceController, runtimeController } from '../control/server'
import { startContext, systemReader } from '../../system/server'
import { campaignRouter, campaignScope } from './runtimeScope'
import { archivedEvaluations, normalizeSnapshot } from './normalize'
import { normalizePortfolio } from './portfolio'
import type { CampaignRecording } from './types'

const base = '/api/strategies/'
const safeCampaign = /^[a-zA-Z0-9][a-zA-Z0-9._-]*$/

async function json(path: string): Promise<unknown> {
  return JSON.parse(await readFile(path, 'utf8'))
}

async function source(root: string) {
  const [factory, monitor] = await Promise.all([
    json(resolve(root, 'factory.json')),
    json(resolve(root, 'monitor/status.json')).catch(() => null),
  ])
  const snapshot = normalizeSnapshot(factory, monitor)
  snapshot.recordingAvailable =
    safeCampaign.test(snapshot.campaignId) &&
    (await stat(resolve(root, 'campaigns', snapshot.campaignId, 'results')).then(
      (entry) => entry.isDirectory(),
      () => false,
    ))
  return { factory, snapshot }
}

export async function readRecording(root: string): Promise<CampaignRecording> {
  const { factory, snapshot } = await source(root)
  if (!safeCampaign.test(snapshot.campaignId)) throw Error('Invalid campaign identifier')
  const folder = resolve(root, 'campaigns', snapshot.campaignId, 'results')
  const files = (await readdir(folder, { withFileTypes: true })).filter(
    (entry) => entry.isFile() && entry.name.endsWith('.json'),
  )
  const records = []
  const published = new Set(snapshot.approved.map((row) => row.id))
  const cutoff = Date.parse(snapshot.updatedAt)
  for (let i = 0; i < files.length; i += 16) {
    const batch = await Promise.all(
      files.slice(i, i + 16).map(async (file) => {
        const raw = await json(resolve(folder, file.name))
        return archivedEvaluations(raw, factory, snapshot)
      }),
    )
    records.push(
      ...batch
        .flat()
        .filter(
          (row) =>
            Date.parse(row.at) <= cutoff &&
            (row.outcome !== 'PASS' || published.has(row.strategy.id)),
        ),
    )
  }
  records.sort(
    (a, b) => Date.parse(a.at) - Date.parse(b.at) || a.strategy.id.localeCompare(b.strategy.id),
  )
  if (!records.length) throw Error('No published evaluations')
  const header = factory as { started_at?: string; workers?: number }
  const start =
    header.started_at && Number.isFinite(Date.parse(header.started_at))
      ? header.started_at
      : records[0].at
  return {
    initial: {
      ...snapshot,
      contractResults: undefined,
      // A recording starts before the first result. Do not leak the final coverage or pass count.
      ...(snapshot.stockUniverse && { stockUniverse: {
        ...snapshot.stockUniverse, coverage: {}, counts: { ...snapshot.stockUniverse.counts, approved: 0, executable: null },
      } }),
      updatedAt: start,
      tested: 0,
      processed: 0,
      testing: [],
      approved: [],
      monitorStatus: 'not recorded',
      monitorApproved: null,
      monitorUpdatedAt: null,
    },
    workers: Math.max(1, Math.min(12, Number(header.workers) || 1)),
    events: records,
  }
}

export function strategyMiddleware(
  root: string,
  runtimeDir = resolve('../zustmme'),
  researchOptions?: ResearchOptions & { executionPython?: string },
): Connect.NextHandleFunction {
  const liveDir = resolve(researchOptions?.executionDir ?? resolve(root, 'live'))
  const databank = databankMiddleware(databankRunner(root))
  const route = campaignRouter(root, (directory, scope) => {
    const live = liveServiceController(root, liveDir, researchOptions?.executionPython, scope)
    const control = campaignController(runtimeController(directory, runtimeDir), live, scope)
    return {
      directory,
      control: (command?: Parameters<typeof control>[0]) => {
        if (scope !== 'paper' && command && ('periodEnd' in command ||
            (command.action === 'start' && !command.executionTarget)))
          return Promise.resolve({ status: 409, body: { error: 'Use a pesquisa ou retome a campanha da conta live selecionada.' } })
        if (command && 'executionTarget' in command && command.executionTarget) {
          const { venue, accountId, environment } = command.executionTarget
          if (scope !== [venue, environment, accountId].join('/'))
            return Promise.resolve({ status: 409, body: { error: 'Selecione a conta da campanha antes de iniciar.' } })
        }
        return control(command)
      },
      research: researchMiddleware(researchRunner(directory, runtimeDir, {
        ...researchOptions, executionDir: liveDir, campaignBase: root, campaignScope: scope,
      })),
      system: systemReader(directory, liveDir, scope, researchOptions?.omexUrl),
      tape: signalTapeReader(directory, liveDir),
    }
  }, liveDir)
  return async (request, response, next) => {
    const path = request.url?.split('?')[0]
    if (!path?.startsWith(base)) return next()
    if (path === databankPath || path.startsWith(databankPath + '/'))
      return databank(request, response, next)
    response.setHeader('Content-Type', 'application/json; charset=utf-8')
    response.setHeader('Cache-Control', 'no-store')
    const reply = (status: number, body: unknown) => {
      response.statusCode = status
      response.end(JSON.stringify(body))
    }
    const writable = path === base + 'control' || path === base + 'period' || path.startsWith(base + 'research')
    if (!localRequestAllowed(request, writable && request.method !== 'GET'))
      return reply(403, { error: 'Local same-origin access required.' })
    const scope = campaignScope(request.headers['x-syfra-campaign-scope'])
    if (!scope) return reply(400, { error: 'Conta ou ambiente de campanha inválido.' })
    let selected
    try {
      selected = await route(scope)
    } catch {
      return reply(503, { error: 'Não foi possível identificar o diretório da campanha desta conta.' })
    }
    const { directory, control: controller, research, tape: readSignalTape } = selected
    if (path === base + 'control') return controlRequest(request, response, controller)
    if (path === base + 'period') return controlRequest(request, response, controller, true)
    if (path === base + 'research' || path.startsWith(base + 'research/'))
      return research(request, response, next)
    if (!['status', 'replay', 'portfolio', 'system', 'mining', 'signals', 'signals/detail'].some((name) => path === base + name))
      return reply(404, { error: 'Unknown resource' })
    if (request.method !== 'GET') {
      response.setHeader('Allow', 'GET')
      return reply(405, { error: 'Read-only endpoint' })
    }
    if (path === base + 'mining') {
      const query = new URLSearchParams(request.url?.split('?')[1])
      if (scope !== 'paper' && query.get('whatIf') !== '1') return reply(403, { error: 'Selecione Paper.' })
      const result = await miningEvidence(directory, query)
      return reply(result.status, result.body)
    }
    if (path === base + 'system') {
      const controller = new AbortController()
      response.once('close', () => controller.abort())
      const result = await selected.system(new URLSearchParams(request.url?.split('?')[1]), controller.signal)
      if (!response.destroyed) reply(result.status, result.body)
      return
    }
    if (path === base + 'signals/detail') {
      const query = signalDetailQuery(new URLSearchParams(request.url?.split('?')[1]))
      if (!query) return reply(400, { error: 'Invalid signal detail query.' })
      if (query.venue !== scope.split('/')[0] || (scope !== 'paper' && query.account !== scope.split('/')[2]))
        return reply(409, { error: 'A avaliação pertence a outra conta.' })
      const result = await readSignalDetail(directory, liveDir, query)
      return reply(result.status, result.body)
    }
    if (path === base + 'signals') {
      const query = signalListQuery(new URLSearchParams(request.url?.split('?')[1]))
      if (!query) return reply(400, { error: 'Invalid signal page query.' })
      const tape = await readSignalTape(query)
      return reply(tape.status === 'unavailable' ? 503 : 200, tape)
    }
    if (path === base + 'portfolio') {
      try {
        const legacy = () => json(resolve(directory, 'monitor/status.json'))
        const snapshot = scope === 'paper'
          ? await json(resolve(directory, 'monitor/portfolio.json')).catch((error: NodeJS.ErrnoException) => {
              if (error.code === 'ENOENT') return legacy()
              throw error
            })
          : await legacy()
        const portfolio = normalizePortfolio(snapshot)
        // Only enrich a pinned selection from the same campaign. A missing Factory
        // report must never hide open positions or leak later results into replay.
        if (portfolio.stockUniverse && !portfolio.replayMs) {
          const factory = await json(resolve(directory, 'factory.json'))
            .then(raw => normalizeSnapshot(raw, null)).catch(() => null)
          if (factory && factory.campaignId === portfolio.campaignId &&
              factory.stockUniverse?.revision === portfolio.stockUniverse.revision) {
            portfolio.stockUniverse.coverage = factory.stockUniverse.coverage
            portfolio.stockUniverse.counts.approved = factory.stockUniverse.counts.approved
          }
        }
        return reply(200, portfolio)
      } catch {
        return reply(200, { unavailable: true, error: 'Paper Monitor snapshot unavailable.' })
      }
    }
    try {
      const payload =
        path === base + 'status' ? (await source(directory)).snapshot : await readRecording(directory)
      reply(200, payload)
    } catch {
      // Keep missing campaign data explicit even when the feed is unavailable.
      reply(200, {
        unavailable: true,
        error:
          path === base + 'status'
            ? 'Local Factory snapshot unavailable.'
            : 'No readable campaign recording.',
      })
    }
  }
}

export function strategyBridge(
  root: string,
  runtimeDir?: string,
  researchOptions?: ResearchOptions & { executionPython?: string },
): Plugin {
  const strategies = strategyMiddleware(root, runtimeDir, researchOptions)
  const power = powerMiddleware(powerRunner(root, researchOptions?.executionDir ?? resolve(root, 'live'),
    runtimeDir ?? resolve('../zustmme')), () => powerBlocked(root))
  const middleware: Connect.NextHandleFunction = (req, res, next) =>
    power(req, res, () => strategies(req, res, next))
  return {
    name: 'syfra-strategy-feed',
    configureServer(server) {
      server.middlewares.use(middleware)
      server.httpServer?.once('close', startContext(root, researchOptions?.omexUrl, () => powerBlocked(root)))
    },
    configurePreviewServer(server) {
      server.middlewares.use(middleware)
      server.httpServer?.once('close', startContext(root, researchOptions?.omexUrl, () => powerBlocked(root)))
    },
  }
}
