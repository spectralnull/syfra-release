import { execFile } from 'node:child_process'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { resolve } from 'node:path'
import { localOwnerBrowser } from '../../server/localPeer'
import { localRequestAllowed } from '../../server/loopback'
import { maxProfileOutput } from '../../research/server'
import {
  isMonitorAction, isLiveService, isWorkerCommand, isPeriodCommand, isWorkerControl,
  type LiveStartTarget, type Operation,
} from './contract'
import { researchWorkersStarted } from './workerSummary'

type Reply = { status: number; body: unknown }
type Controller = (command?: Operation) => Promise<Reply>
type LiveStartCheck = {
  executionTarget: LiveStartTarget
  campaignId: string | null
  revision: number
  requestId: string
  expectedRevision: number
}
type LiveServiceController = (
  operation: 'status' | 'check' | 'ensure',
  check?: LiveStartCheck,
) => Promise<Reply>
const unavailable = 'Worker controller unavailable. Check the local runtime installation.'
const maxBody = 1024

export function runtimeController(stateDir: string, runtimeDir: string): Controller {
  return (command) =>
    new Promise((resolveReply) => {
      const action = !command ? 'status' : 'periodEnd' in command ? 'period' : 'command'
      const args = ['-B', '-m', 'research.scoped_control', '--runtime', resolve(runtimeDir), '--state-dir', stateDir, action]
      const child = execFile(
        'python3',
        args,
        {
          encoding: 'utf8',
          timeout: 12_000,
          maxBuffer: maxProfileOutput,
        },
        (error, stdout) => {
          if (!error) {
            try {
              const result = JSON.parse(stdout)
              if (
                [200, 202, 400, 409, 503].includes(result.status) &&
                (isWorkerControl(result.body) ||
                  (result.status >= 400 && typeof result.body?.error === 'string'))
              ) {
                resolveReply(result)
                return
              }
            } catch {
              /* Missing or incompatible runtime. */
            }
          }
          resolveReply({
            status: command ? 503 : 200,
            body: { available: false, error: unavailable },
          })
        },
      )
      // The interpreter can be absent or exit before reading stdin.
      child.stdin?.on('error', () => {})
      child.stdin?.end(command ? JSON.stringify(command) : undefined)
    })
}

export function liveServiceController(
  root: string,
  liveDir: string,
  python = 'python3',
  scope = 'paper',
): LiveServiceController {
  return (operation, check) => new Promise((done) => {
    const child = execFile(
      python,
      ['-B', '-m', 'execution.factory_start', '--state-dir', root, '--live-dir', liveDir, operation],
      { timeout: operation === 'ensure' ? 30_000 : 8_000, maxBuffer: 16_384, encoding: 'utf8' },
      (failure, stdout) => {
        try {
          if (!failure) {
            const result = JSON.parse(stdout)
            if ((result.status === 200 && isLiveService(result.body)) ||
                ([400, 409, 503].includes(result.status) && typeof result.body?.error === 'string')) {
              done(result)
              return
            }
          }
        } catch {
          /* The child may time out or return an incomplete response. */
        }
        done({
          status: 503,
          body: { error: 'Live executor service unavailable. Check syfra-execution.service.' },
        })
      },
    )
    child.stdin?.on('error', () => {})
    const [venue, environment, accountId] = scope.split('/')
    const target = (venue === 'bybit' || venue === 'bingx') && accountId ? { venue, environment, accountId } : null
    child.stdin?.end(check ? JSON.stringify(check) : target ? JSON.stringify({ executionTarget: target }) : undefined)
  })
}

/** Each half has its own authority: AlgoMaker owns the campaign, syfra owns the execution service. */
export function campaignController(algoMaker: Controller, live: LiveServiceController, scope = 'paper'): Controller {
  return async (command) => {
    if (!command) {
      const [current, service] = await Promise.all([
        algoMaker(), live('status').catch(() => ({ body: { state: 'unknown' } })),
      ])
      if (isWorkerControl(current.body)) {
        const liveService = isLiveService(service.body) ? service.body : { state: 'unknown' as const }
        const support = current.body.monitorControlSupported === true &&
          (scope === 'paper' ? current.body.paperEntries !== false :
            current.body.paperEntries === false && current.body.campaignId !== null &&
            liveService.state === 'active' && liveService.monitorCampaignId === current.body.campaignId)
        return { status: current.status, body: { ...current.body, monitorControlSupported: support, liveService } }
      }
      return current
    }
    if ('action' in command && isMonitorAction(command.action)) {
      let methods = command.monitorExecution
      let protection = methods?.protection
      if ((methods?.entry.mode === 'fok' || methods?.exit.mode === 'fok') && !scope.startsWith('bingx/'))
        return { status: 409, body: { error: 'Limit FOK exige uma campanha live na BingX.' } }
      if (protection && !scope.startsWith('bingx/'))
        return { status: 409, body: { error: 'A proteção personalizada exige uma campanha live na BingX.' } }
      if (scope !== 'paper') {
        if (command.paperWalletId) return { status: 409, body: { error: 'A campanha selecionada pertence a uma conta live.' } }
        if (command.action === 'resume-monitor' && scope.startsWith('bingx/')) {
          const current = await algoMaker()
          if (!isWorkerControl(current.body) || !current.body.available)
            return { status: 503, body: { error: unavailable } }
          const { revision, monitorExecution } = current.body
          // An older command can only return a recorded native receipt or fail its revision check.
          if (revision > command.expectedRevision) return algoMaker(command)
          if (revision !== command.expectedRevision)
            return { status: 409, body: { error: 'A revisão do Monitor mudou. Atualize o status.', revision } }
          methods = monitorExecution ?? undefined
          protection = methods?.protection
        }
        const service = await live('status')
        if (!isLiveService(service.body) || service.body.state !== 'active' ||
            !command.campaignId || service.body.monitorCampaignId !== command.campaignId)
          return { status: 409, body: { error: 'Aguardando o executor atualizado e a campanha da conta selecionada.' } }
        if ((methods?.entry.mode === 'fok' || methods?.exit.mode === 'fok') && service.body.bingxOrderTypes !== true)
          return { status: 409, body: { error: 'Atualize o executor BingX antes de usar Limit FOK.' } }
        if (protection && service.body.bingxProtection !== true)
          return { status: 409, body: { error: 'O executor da campanha ainda não está pronto para a proteção personalizada.' } }
        if (command.action === 'configure-monitor' && command.monitorExecution?.entry.mode === 'market' &&
            service.body.bybitBracket === true)
          return { status: 409, body: { error: 'Na Bybit, esta campanha exige stop anexado e limite de slippage. Escolha uma entrada limite.' } }
      } else {
        const current = await algoMaker()
        if (!isWorkerControl(current.body) || !current.body.available || current.body.paperEntries === false ||
            !command.paperWalletId || current.body.paperWalletId !== command.paperWalletId)
          return { status: 409, body: { error: 'Selecione a carteira Paper da campanha.' } }
      }
      return algoMaker(command)
    }
    if (!('action' in command) || command.action !== 'start') return algoMaker(command)
    const { executionTarget, ...workerCommand } = command
    const current = await algoMaker()
    if (!isWorkerControl(current.body) || !current.body.available)
      return { status: 503, body: { error: unavailable } }
    const state = current.body
    if (state.lastCommand?.action === 'reset')
      return { status: 409, body: { error: 'Select a new research campaign after resetting the Factory.' } }
    if (!executionTarget && state.paperEntries === false) {
      return { status: 409, body: { error: 'Select the campaign’s live account to resume it.' } }
    }
    const retry = state.lastCommand?.action === 'start' &&
      state.lastCommand.requestId === command.requestId &&
      state.revision === command.expectedRevision + 1
    if (state.revision !== command.expectedRevision && !retry) {
      // A prior paper receipt may still be retried through the controller's durable journal.
      if (!executionTarget) return algoMaker(workerCommand)
      return { status: 409, body: { error: 'Controller revision changed. Refresh worker status.' } }
    }
    const receipt = { requestId: command.requestId, expectedRevision: command.expectedRevision }
    if (executionTarget) {
      const preflight = await live('check', {
        executionTarget, ...receipt, campaignId: state.campaignId, revision: state.revision,
      })
      if (preflight.status !== 200) return preflight
      if (isLiveService(preflight.body) && 'confirmed' in preflight.body && preflight.body.confirmed === true)
        return { status: 202, body: { ...state, liveService: { state: preflight.body.state } } }
    }
    let result: Reply = { status: 202, body: state }
    if (!researchWorkersStarted(state)) result = await algoMaker(workerCommand)
    if (!executionTarget || result.status !== 202 || !isWorkerControl(result.body)) return result
    const accepted = result.body
    const service = await live('ensure', {
      executionTarget, ...receipt, campaignId: accepted.campaignId, revision: accepted.revision,
    })
    if (service.status !== 200 || !isLiveService(service.body)) return service
    return { status: 202, body: { ...accepted, liveService: { state: service.body.state } } }
  }
}

export async function controlRequest(
  req: IncomingMessage,
  res: ServerResponse,
  run: Controller,
  period = false,
  verifyOwner = localOwnerBrowser,
) {
  function reply(status: number, body: unknown) {
    res.statusCode = status
    res.end(JSON.stringify(body))
  }
  if (!localRequestAllowed(req, req.method !== 'GET'))
    return reply(403, { error: 'Local same-origin access required.' })
  let command: Operation | undefined
  if (req.method === 'POST') {
    if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') {
      return reply(415, { error: 'Send an application/json command.' })
    }
    if (Number(req.headers['content-length']) > maxBody)
      return reply(413, { error: 'Command too large.' })
    try {
      const chunks: Buffer[] = []
      let size = 0
      for await (const chunk of req.iterator({ destroyOnReturn: false })) {
        const bytes = Buffer.from(chunk)
        size += bytes.length
        if (size > maxBody) {
          req.resume()
          return reply(413, { error: 'Command too large.' })
        }
        chunks.push(bytes)
      }
      const value = JSON.parse(Buffer.concat(chunks).toString('utf8'))
      if (period ? isPeriodCommand(value) : isWorkerCommand(value)) command = value
      else return reply(400, { error: 'Invalid worker command.' })
    } catch {
      return reply(400, { error: 'Invalid JSON command.' })
    }
  } else if (req.method !== 'GET' || period) {
    res.setHeader('Allow', period ? 'POST' : 'GET, POST')
    return reply(405, { error: 'Unsupported control method.' })
  }
  try {
    if (command && 'action' in command && isMonitorAction(command.action) && !await verifyOwner(req))
      return reply(403, { error: 'Abra o Syfra no navegador do usuário local para controlar o Monitor.' })
    const result = await run(command)
    reply(result.status, result.body)
  } catch {
    reply(503, { available: false, error: unavailable })
  }
}
