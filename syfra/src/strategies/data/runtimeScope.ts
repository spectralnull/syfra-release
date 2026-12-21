import { execFile } from 'node:child_process'
import { isAbsolute } from 'node:path'
import { promisify } from 'node:util'

const run = promisify(execFile)

export function campaignScope(header: string | string[] | undefined): string | null {
  if (header === undefined || header === 'paper') return 'paper'
  return typeof header === 'string' &&
    /^(?:bybit\/(?:mainnet|testnet)|bingx\/(?:mainnet|vst))\/[A-Za-z0-9_-]{1,64}$/.test(header) ? header : null
}

// The runtime persists the owner of the original state directory on first resolution.
// Simultaneous polling requests share that lookup and the resolved signal tape reader.
export function campaignRouter<T>(base: string, make: (directory: string, scope: string) => T, liveDir?: string) {
  const routes = new Map<string, Promise<T>>()
  return (scope: string) => {
    const cached = routes.get(scope)
    if (cached) return cached
    const pending = run('python3', ['-B', '-m', 'research.account_runtime', '--state-dir', base, 'resolve', scope],
      { timeout: 15000, maxBuffer: 4096, env: { ...process.env, ...(liveDir && { SYFRA_EXECUTION_DIR: liveDir }) } }).then(({ stdout }) => {
        const directory: unknown = JSON.parse(stdout).root
        if (typeof directory !== 'string' || !isAbsolute(directory)) throw Error('Invalid campaign directory.')
        return make(directory, scope)
      })
    routes.set(scope, pending)
    if (routes.size > 64) routes.delete(routes.keys().next().value!)
    void pending.catch(() => { if (routes.get(scope) === pending) routes.delete(scope) })
    return pending
  }
}
