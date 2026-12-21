import type { ExecutionStatus } from './contracts'

export class ExecutionReadError extends Error {
  constructor(
    readonly diagnostic: 'execution_transport' | 'execution_status',
    readonly detail: string | number | true,
    readonly retryable: boolean,
  ) {
    super(
      diagnostic === 'execution_transport'
        ? 'Could not complete the read from the local execution endpoint.'
        : typeof detail === 'number' ? `Execution status returned HTTP ${detail}.` : String(detail),
    )
  }
}

async function getStatus(includePaper: boolean, signal: AbortSignal): Promise<ExecutionStatus> {
  signal.throwIfAborted()
  // The local bridge gives the Python status readers 10 s and runs them in parallel.
  const deadline = AbortSignal.any([signal, AbortSignal.timeout(12_000)])
  const invalid = () => new ExecutionReadError('execution_status', 'Invalid execution status response.', false)
  try {
    const response = await fetch(includePaper ? '/api/execution' : '/api/execution?scope=live', {
      credentials: 'same-origin',
      cache: 'no-store',
      signal: deadline,
    })
    if (!response.ok)
      throw new ExecutionReadError('execution_status', response.status, [502, 503, 504].includes(response.status))
    if (!response.headers.get('content-type')?.includes('application/json')) throw invalid()
    const data = await response.json()
    if (
      !data ||
      (data.live !== null && !Array.isArray(data.live?.accounts)) ||
      (data.paper !== null && !Array.isArray(data.paper?.wallets))
    ) throw invalid()
    return data
  } catch (error) {
    signal.throwIfAborted()
    if (error instanceof ExecutionReadError) throw error
    if (error instanceof SyntaxError) throw invalid()
    throw new ExecutionReadError('execution_transport', true, true)
  }
}

export async function readExecutionStatus(
  includePaper: boolean, signal: AbortSignal, onRetry: (error: ExecutionReadError) => void,
) {
  try {
    return await getStatus(includePaper, signal)
  } catch (error) {
    signal.throwIfAborted()
    if (!(error instanceof ExecutionReadError) || !error.retryable) throw error
    onRetry(error)
  }
  await new Promise<void>((resolve, reject) => {
    signal.throwIfAborted()
    const cancel = () => {
      clearTimeout(timer)
      reject(signal.reason)
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', cancel)
      resolve()
    }, 500)
    signal.addEventListener('abort', cancel, { once: true })
  })
  return getStatus(includePaper, signal)
}
