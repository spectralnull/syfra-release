import { execFile } from 'node:child_process'
import { timingSafeEqual } from 'node:crypto'
import { access, open } from 'node:fs/promises'
import { constants } from 'node:fs'
import type { IncomingMessage } from 'node:http'
import { homedir } from 'node:os'
import { resolve } from 'node:path'
import type { Connect, Plugin } from 'vite'
import { campaignRouter } from '../strategies/data/runtimeScope'
import { localRequestAllowed } from '../server/loopback'
import { powerBlocked } from '../server/power'
import { localOwnerBrowser, localPeerIsOwner } from '../server/localPeer'
import type { ExecutionCommand, ExecutionStatus, ManualEntryDraft } from './contracts'
import { manualContract, validAmount } from './allocation'
import { isManualOrderAction, isPaperCloseAction, requiresExecutionAuthorization } from './contracts'

type Service = 'paper' | 'live'
type Projection = NonNullable<ExecutionStatus['paper' | 'live']>
type Runner = (service: Service, command?: ExecutionCommand) => Promise<Projection>
type BybitCredentials = { apiKey: string; apiSecret: string }
type RegisterBybit = (credentials: BybitCredentials) => Promise<unknown>

class RequestError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message)
  }
}

function requiredKeys(obj: Record<string, unknown>, keys: string[]) {
  return Object.keys(obj).length === keys.length && keys.every((k) => Object.hasOwn(obj, k))
}

async function readJsonBody(req: IncomingMessage, limit: number): Promise<unknown> {
  if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json')
    throw new RequestError(415, 'Send JSON.')
  const chunks: Buffer[] = []
  let size = 0
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    size += Buffer.byteLength(chunk)
    if (size > limit) {
      req.resume()
      throw new RequestError(413, 'Command too large.')
    }
    chunks.push(Buffer.from(chunk))
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8'))
  } catch {
    throw new RequestError(400, 'Invalid JSON.')
  }
}

function bybitCredentials(body: unknown): BybitCredentials {
  if (body && typeof body === 'object' && !Array.isArray(body)) {
    const obj = body as Record<string, unknown>
    const valid = (v: unknown): v is string => typeof v === 'string' && /^[!-~]{1,512}$/.test(v)
    if (requiredKeys(obj, ['apiKey', 'apiSecret']) && valid(obj.apiKey) && valid(obj.apiSecret))
      return { apiKey: obj.apiKey, apiSecret: obj.apiSecret }
  }
  throw new RequestError(400, 'Informe a API key e o secret da Bybit Mainnet.')
}

async function requireOwnerBrowser(req: IncomingMessage, verifyLocalPeer: typeof localPeerIsOwner) {
  if (!(await localOwnerBrowser(req, verifyLocalPeer)))
    throw new RequestError(403, 'Confirme no navegador local aberto pelo mesmo usuário Linux do syfra.')
}
const uuid = (v: unknown) =>
  typeof v === 'string' && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(v)
const paperWalletId = /^[a-z0-9][a-z0-9_-]{0,39}$/
const paperSymbol = /^[A-Z0-9][A-Z0-9-]{0,51}USDT$/

function parseCommand(value: unknown): ExecutionCommand {
  if (!value || typeof value !== 'object' || Array.isArray(value))
    throw new RequestError(400, 'Invalid command.')
  const cmd = value as Record<string, unknown>
  const base = ['requestId', 'action', 'expectedRevision']
  const id = uuid(cmd.requestId)
  if (!id || !Number.isSafeInteger(cmd.expectedRevision) || Number(cmd.expectedRevision) < 0)
    throw new RequestError(400, 'Provide a request ID and current revision.')
  if (cmd.action === 'reconcile-entry') {
    if (requiredKeys(cmd, [...base, 'accountId', 'clientId']) &&
      typeof cmd.accountId === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(cmd.accountId) &&
      typeof cmd.clientId === 'string' && /^sf[a-f0-9]{32}$/.test(cmd.clientId))
      return value as ExecutionCommand
  } else if (cmd.action === 'refresh-catalog') {
    if (
      requiredKeys(cmd, [...base, 'environment']) &&
      (cmd.environment === 'mainnet' || cmd.environment === 'vst')
    )
      return value as ExecutionCommand
  } else if (cmd.action === 'paper-create' || cmd.action === 'paper-resume') {
    const create = cmd.action === 'paper-create'
    if (
      requiredKeys(cmd, [...base, 'walletId', ...(create ? ['initialCapitalUsdt'] : [])]) &&
      typeof cmd.walletId === 'string' &&
      paperWalletId.test(cmd.walletId) &&
      (!create || typeof cmd.initialCapitalUsdt === 'string')
    )
      return value as ExecutionCommand
  } else if (cmd.action === 'paper-close' || cmd.action === 'paper-close-all') {
    const fields = [...base, 'walletId']
    if (typeof cmd.walletId === 'string' && paperWalletId.test(cmd.walletId)) {
      if (cmd.action === 'paper-close-all' && requiredKeys(cmd, fields)) return value as ExecutionCommand
      const one = [...fields, 'symbol', 'openedMs']
      const net = cmd.intervention === 'NET_DRAG' && (cmd.side === 'long' || cmd.side === 'short') &&
        validAmount(cmd.quantity, 'order') &&
        [cmd.strategyId, cmd.campaignId].every(s => s === null || typeof s === 'string' && s.length <= 512) &&
        requiredKeys(cmd, [...one, 'intervention', 'side', 'quantity', 'campaignId', 'strategyId'])
      if (cmd.action === 'paper-close' && (requiredKeys(cmd, one) || net) &&
          typeof cmd.symbol === 'string' && paperSymbol.test(cmd.symbol) &&
          typeof cmd.openedMs === 'number' && Number.isSafeInteger(cmd.openedMs) && cmd.openedMs > 0)
        return value as ExecutionCommand
    }
  } else if (['save-allocation', 'manual-open', 'manual-close', 'manual-cancel', 'manual-chase', 'manual-stop-chase'].includes(String(cmd.action))) {
    const common = [...base, 'accountId']
    if (typeof cmd.accountId !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(cmd.accountId))
      throw new RequestError(400, 'Invalid execution account.')
    if (cmd.action === 'save-allocation' && requiredKeys(cmd, [...common, 'manualUsdt', 'monitorUsdt']) &&
      validAmount(cmd.manualUsdt, 'allocation') && validAmount(cmd.monitorUsdt, 'allocation'))
      return value as ExecutionCommand
    if (cmd.action === 'manual-open') {
      const market = cmd.orderType === 'market'
      const fields = [...common, 'symbol', 'side', market ? 'orderType' : 'limitPrice']
      if (typeof cmd.symbol === 'string' && manualContract.test(cmd.symbol) &&
        (cmd.side === 'long' || cmd.side === 'short') && (market || validAmount(cmd.limitPrice, 'order'))) {
        // Older clients reviewed a nominal cap and an IOC. Preserve that request unchanged.
        if (!market && requiredKeys(cmd, [...fields, 'notionalUsdt']) && validAmount(cmd.notionalUsdt, 'order')) return value as ExecutionCommand
        if (requiredKeys(cmd, [...fields, ...(market ? [] : ['timeInForce']), 'marginUsdt', 'expectedLeverage']) &&
          (market || validValidity(cmd.timeInForce)) && validAmount(cmd.marginUsdt, 'order') &&
          validAmount(cmd.expectedLeverage, 'order') && !cmd.expectedLeverage.startsWith('0')) return value as ExecutionCommand
      }
    }
    if (cmd.action === 'manual-close' && requiredKeys(cmd, [...common, 'entryId', 'quantity']) &&
      typeof cmd.entryId === 'string' && /^sf[a-f0-9]{32}$/.test(cmd.entryId) && validAmount(cmd.quantity, 'order'))
      return value as ExecutionCommand
    if (cmd.action === 'manual-close' && typeof cmd.positionRef === 'string' && /^[a-f0-9]{64}$/.test(cmd.positionRef)
        && validAmount(cmd.quantity, 'order')) {
      const fields = [...common, 'positionRef', 'quantity', 'orderType']
      if (cmd.orderType === 'market' && (requiredKeys(cmd, fields) ||
          cmd.intervention === 'NET_DRAG' && (cmd.side === 'long' || cmd.side === 'short') &&
          requiredKeys(cmd, [...fields, 'side', 'intervention']))
          || cmd.orderType === 'limit' && validAmount(cmd.limitPrice, 'order') &&
            (requiredKeys(cmd, [...fields, 'limitPrice']) ||
              requiredKeys(cmd, [...fields, 'limitPrice', 'timeInForce']) && validValidity(cmd.timeInForce)))
        return value as ExecutionCommand
    }
    if ((cmd.action === 'manual-cancel' || cmd.action === 'manual-stop-chase')
        && requiredKeys(cmd, [...common, 'ticketId']) && uuid(cmd.ticketId))
      return value as ExecutionCommand
    if (cmd.action === 'manual-chase' && requiredKeys(cmd, [...common, 'ticketId', 'expectedClientId',
      'mode', 'limitPrice', 'boundPrice', 'remainingQty', 'quotedAtMs']) && uuid(cmd.ticketId)
      && typeof cmd.expectedClientId === 'string' && /^sf[a-f0-9]{32}$/.test(cmd.expectedClientId)
      && (cmd.mode === 'once' || cmd.mode === 'continuous') && validAmount(cmd.limitPrice, 'order')
      && validAmount(cmd.remainingQty, 'order') && validAmount(cmd.boundPrice, 'order')
      && Number.isSafeInteger(cmd.quotedAtMs) && Number(cmd.quotedAtMs) > 0)
      return value as ExecutionCommand
  } else if (
    ['connect', 'watch', 'arm', 'arm-research', 'disarm'].includes(String(cmd.action)) &&
    typeof cmd.accountId === 'string' &&
    /^[A-Za-z0-9_-]{1,64}$/.test(cmd.accountId)
  ) {
    const research = cmd.action === 'arm-research'
    const needsPolicy = cmd.action === 'watch' || cmd.action === 'arm' || research
    if (
      requiredKeys(cmd, [
        ...base,
        'accountId',
        ...(needsPolicy ? ['policyRef'] : []),
        ...(research ? ['researchRequestId'] : []),
      ]) &&
      (!research || uuid(cmd.researchRequestId)) &&
      (!needsPolicy || (typeof cmd.policyRef === 'string' && /^[0-9a-f]{64}$/.test(cmd.policyRef)))
    )
      return value as ExecutionCommand
  }
  throw new RequestError(400, 'Unknown or incomplete execution command.')
}

function validValidity(value: unknown) {
  return value === 'GTC' || value === 'IOC' || value === 'FOK'
}

type QuoteQuery = { accountId: string } & ManualEntryDraft
type QuoteReader = (query: QuoteQuery) => Promise<unknown>
type ChaseQuery = { accountId: string; ticketId: string }

function readChaseQuery(params: URLSearchParams): ChaseQuery {
  const accountId = params.get('accountId'), ticketId = params.get('ticketId')
  if (params.size !== 2 || !accountId || !/^[a-zA-Z0-9_-]{1,64}$/.test(accountId) || !ticketId || !uuid(ticketId))
    throw new RequestError(400, 'Conta ou ticket de Chase inválido.')
  return { accountId, ticketId }
}

function readQuoteQuery(params: URLSearchParams): QuoteQuery {
  const query = Object.fromEntries(params)
  const market = query.orderType === 'market'
  const fields = ['accountId', 'symbol', 'side', 'marginUsdt', ...(market ? ['orderType'] : ['limitPrice', 'timeInForce'])]
  if (params.size !== fields.length || !requiredKeys(query, fields) ||
      !/^[a-zA-Z0-9_-]{1,64}$/.test(query.accountId ?? '') || !manualContract.test(query.symbol ?? '') ||
      !['long', 'short'].includes(query.side) || !validAmount(query.marginUsdt, 'order') ||
      (!market && (!validValidity(query.timeInForce) || !validAmount(query.limitPrice, 'order'))))
    throw new RequestError(400, 'Parâmetros inválidos para revisar a ordem manual.')
  return query as unknown as QuoteQuery
}

function workerJson(python: string, args: string[], cwd: string, timeout: number,
  unavailable: string, input?: ExecutionCommand | QuoteQuery | ChaseQuery | (BybitCredentials & { environment: 'mainnet' })): Promise<unknown> {
  return new Promise((done, reject) => {
    const child = execFile(python, args, { cwd, encoding: 'utf8', timeout, maxBuffer: 2 * 1024 * 1024 },
      (failure, stdout) => {
        try {
          const parsed = JSON.parse(stdout)
          if (typeof parsed?.error === 'string') {
            const status = Number(parsed.code ?? parsed.status)
            reject(new RequestError([400, 403, 404, 409, 422, 429, 502, 503].includes(status) ? status : 409, parsed.error))
          } else if (!failure) done(parsed)
          else reject(new RequestError(503, unavailable))
        } catch {
          const paperTimeout = args.includes('execution.paper_status') && failure?.killed && failure.signal === 'SIGTERM'
          reject(new RequestError(503, paperTimeout ? 'Paper wallet status reader timed out.' : unavailable))
        }
      })
    child.stdin?.on('error', () => {})
    child.stdin?.end(input ? JSON.stringify(input) : undefined)
  })
}

function liveArgs(root: string, liveDir: string, operation: string) {
  return ['-B', '-m', 'execution.worker', '--state-dir', liveDir,
    '--signals-db', resolve(root, 'monitor/signals.sqlite3'), '--factory', resolve(root, 'factory.json'), operation]
}

async function paperClosePython(fallback: string) {
  if (process.env.ALGOMAKER_PYTHON) return process.env.ALGOMAKER_PYTHON
  const engine = resolve(homedir(), '.local/share/algomaker/motor/0.0.219/tools/mm-engine/bin/python')
  return access(engine, constants.X_OK).then(() => engine, () => fallback)
}

export function executionRunner(
  root: string,
  runtime: string,
  liveDir: string,
  livePython = 'python3',
): Runner {
  const paperDirectory = campaignRouter(root, (directory) => directory, liveDir)
  return async (service, command) => {
    const paperRoot = service === 'paper' ? await paperDirectory('paper') : ''
    const op = command ? 'command' : 'status'
    const paperClose = service === 'paper' && command && isPaperCloseAction(command.action)
    const paperWalletCommand = service === 'paper' && command && !paperClose
    const args = service === 'live' ? liveArgs(root, liveDir, op) : paperWalletCommand
      ? ['-B', resolve(runtime, 'monitor/wallets.py'), '--state-dir', paperRoot, op]
      : ['-B', '-m', paperClose ? 'execution.paper_close' : 'execution.paper_status',
          '--runtime', runtime, '--state-dir', paperRoot]
    const unavailable = service === 'live' ? 'Live execution service unavailable.' :
      paperClose ? 'Não foi possível confirmar o fechamento Paper. Atualize a carteira.' :
        command ? 'Paper wallet service unavailable.' : 'Paper wallet status reader is unavailable.'
    const python = service === 'live' ? livePython : paperClose ? await paperClosePython(livePython) : 'python3'
    const projection = await workerJson(python, args,
      paperWalletCommand ? runtime : process.cwd(), command ? 90000 : 10000, unavailable, command)
    if (projection && typeof projection === 'object' && 'revision' in projection && Number.isSafeInteger(projection.revision) &&
        (service === 'paper' ? 'wallets' in projection && Array.isArray(projection.wallets) :
          'signalVenue' in projection && projection.signalVenue === 'bybit' && 'accounts' in projection && Array.isArray(projection.accounts)))
      return projection as Projection
    throw new RequestError(503, unavailable)
  }
}

async function authorized(candidate: string | undefined, liveDir: string, configured?: string) {
  if (!candidate || candidate.length > 512) return false
  let token = configured
  if (!token) {
    const handle = await open(
      resolve(liveDir, 'control.token'),
      constants.O_RDONLY | constants.O_NOFOLLOW,
    ).catch(() => null)
    if (!handle) return false
    try {
      const stat = await handle.stat()
      if (!stat.isFile() || stat.mode & 0o077 || stat.size > 513 || stat.uid !== process.getuid?.())
        return false
      token = (await handle.readFile('utf8')).trim()
    } finally {
      await handle.close()
    }
  }
  const a = Buffer.from(candidate),
    b = Buffer.from(token)
  return b.length >= 32 && a.length === b.length && timingSafeEqual(a, b)
}

export function executionMiddleware(
  run: Runner,
  verify: (token?: string) => Promise<boolean>,
  readQuote?: QuoteReader,
  readChase?: (query: ChaseQuery) => Promise<unknown>,
  verifyLocalPeer = localPeerIsOwner,
  registerBybit?: RegisterBybit,
  blocked?: () => Promise<boolean>,
): Connect.NextHandleFunction {
  return async (req, res, next) => {
    const path = req.url?.split('?')[0]
    const isQuote = path === '/api/execution/manual-quote'
    const isChase = path === '/api/execution/manual-chase-quote'
    const isRegisterBybit = path === '/api/execution/accounts/bybit'
    if (!isQuote && !isChase && !isRegisterBybit && path !== '/api/execution') return next()
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('Content-Type', 'application/json; charset=utf-8')
    res.setHeader('X-Content-Type-Options', 'nosniff')
    try {
      if (!localRequestAllowed(req, req.method !== 'GET'))
        throw new RequestError(403, 'Use the local syfra origin.')
      const params = new URL(req.url!, 'http://localhost').searchParams
      if (isRegisterBybit) {
        if (req.method !== 'POST') {
          res.setHeader('Allow', 'POST')
          throw new RequestError(405, 'Use POST para conectar a conta.')
        }
        if (params.size) throw new RequestError(400, 'Use apenas o formulário de conexão.')
        await requireOwnerBrowser(req, verifyLocalPeer)
        if (!registerBybit) throw new RequestError(503, 'Cadastro da Bybit indisponível.')
        const credentials = bybitCredentials(await readJsonBody(req, 4096))
        const receipt = await registerBybit(credentials)
        if (!receipt || typeof receipt !== 'object' || !('accountId' in receipt) ||
            typeof receipt.accountId !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(receipt.accountId))
          throw new RequestError(503, 'Resposta de cadastro da Bybit inválida. Atualize a conta.')
        res.statusCode = 200
        res.end(JSON.stringify({ accountId: receipt.accountId }))
        return
      }
      if (isQuote || isChase) {
        if (req.method !== 'GET') {
          res.setHeader('Allow', 'GET')
          throw new RequestError(405, 'A revisão da ordem aceita apenas leitura.')
        }
        if ((isQuote && !readQuote) || (isChase && !readChase)) throw new RequestError(503, 'Prévia manual indisponível.')
        const quote = isChase ? await readChase!(readChaseQuery(params)) : await readQuote!(readQuoteQuery(params))
        res.statusCode = 200
        res.end(JSON.stringify(quote))
        return
      }
      const scopes = params.getAll('scope')
      if (scopes.length > 1 || (scopes.length && scopes[0] !== 'live'))
        throw new RequestError(400, 'Unknown execution status scope.')
      const liveOnly = scopes[0] === 'live'
      let command: ExecutionCommand | undefined
      let selected: Service | undefined
      let updated: Projection | undefined
      if (req.method === 'POST') {
        command = parseCommand(await readJsonBody(req, 16384))
        selected = command.action.startsWith('paper-') ? 'paper' : 'live'
        if (liveOnly && selected === 'paper')
          throw new RequestError(400, 'Paper wallet commands require the paper view.')
        const confirmation = req.headers['x-syfra-confirm']
        const token = req.headers['x-syfra-authorization']
        const paperClose = isPaperCloseAction(command.action)
        if (confirmation !== undefined || paperClose) {
          if ((!paperClose && !isManualOrderAction(command.action)) || confirmation !== command.requestId || token !== undefined
              || (command.action === 'manual-open' && !('marginUsdt' in command)))
            throw new RequestError(403, 'Confirmação inválida para esta operação.')
          await requireOwnerBrowser(req, verifyLocalPeer)
        } else if (requiresExecutionAuthorization(command.action) &&
            !(await verify(typeof token === 'string' ? token : undefined))) {
          throw new RequestError(403, 'A valid local execution authorization token is required.')
        }
        if (command.action !== 'disarm' && await blocked?.())
          throw new RequestError(409, 'Serviços desligados ou em transição. Use o botão geral do Syfra.')
        updated = await run(selected, command)
      } else if (req.method !== 'GET') {
        res.setHeader('Allow', 'GET, POST')
        throw new RequestError(405, 'Unsupported execution method.')
      }
      const body: Record<string, unknown> = { paper: null }
      const services: Service[] = liveOnly ? ['live'] : ['paper', 'live']
      await Promise.all(
        services.map(async (service) => {
          try {
            body[service] = service === selected ? updated : await run(service)
          } catch (failure) {
            body[service] = null
            body[service + 'Error'] =
              failure instanceof RequestError ? failure.message : 'Service unavailable.'
          }
        }),
      )
      res.statusCode = 200
      res.end(JSON.stringify(body))
    } catch (failure) {
      res.statusCode = failure instanceof RequestError ? failure.status : 503
      res.end(
        JSON.stringify({
          error:
            failure instanceof RequestError ? failure.message : 'Execution service unavailable.',
        }),
      )
    }
  }
}

export function executionBridge(
  root: string,
  runtime: string,
  liveDir: string,
  token?: string,
  livePython?: string,
): Plugin {
  const middleware = executionMiddleware(
    executionRunner(root, runtime, liveDir, livePython),
    (value) => authorized(value, liveDir, token),
    (query) => workerJson(livePython ?? 'python3', liveArgs(root, liveDir, 'manual-quote'),
      process.cwd(), 45000, 'Não foi possível consultar a prévia da ordem.', query),
    (query) => workerJson(livePython ?? 'python3', liveArgs(root, liveDir, 'chase-quote'),
      process.cwd(), 45000, 'Não foi possível consultar a prévia do Chase.', query),
    localPeerIsOwner,
    (credentials) => workerJson(livePython ?? 'python3', liveArgs(root, liveDir, 'onboard-bybit'),
      process.cwd(), 90000, 'Não foi possível verificar o cadastro da Bybit. Atualize a conta antes de repetir.',
      { ...credentials, environment: 'mainnet' }),
    () => powerBlocked(root),
  )
  return {
    name: 'syfra-execution',
    configureServer(server) {
      server.middlewares.use(middleware)
    },
    configurePreviewServer(server) {
      server.middlewares.use(middleware)
    },
  }
}
