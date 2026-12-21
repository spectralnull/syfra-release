import type { ResearchAgent, ResearchAgentConfig, ResearchAgentSettings } from './contract'

export const providerLabels = { codex: 'Codex', claude: 'Claude Code' } as const
export const mcpLabels = { official: 'MCP oficial do AlgoMaker', none: 'Sem MCP externo', custom: 'MCP personalizado' } as const

export function isResearchAgent(value: unknown): value is ResearchAgent {
  if (!value || typeof value !== 'object') return false
  const agent = value as Partial<ResearchAgent>
  return (agent.provider === 'codex' || agent.provider === 'claude') && typeof agent.model === 'string' &&
    (agent.mcpMode === 'official' || agent.mcpMode === 'none' || agent.mcpMode === 'custom')
}

export function describeAgent(agent: ResearchAgent) {
  return [providerLabels[agent.provider], agent.model, mcpLabels[agent.mcpMode]].filter(Boolean).join(' · ')
}

export function agentFormConfig(agent: ResearchAgent, url: string, tools: string): ResearchAgentConfig {
  const config = { ...agent, model: agent.model.trim(), mcpUrl: '', mcpTools: [] as string[] }
  if (agent.mcpMode !== 'custom') return config
  let endpoint: URL
  try { endpoint = new URL(url.trim()) } catch { throw Error('Informe uma URL de servidor MCP válida.') }
  const local = endpoint.hostname === 'localhost' || endpoint.hostname === '[::1]' || /^127\.[\d.]+$/.test(endpoint.hostname)
  if (endpoint.protocol !== 'https:' && !(endpoint.protocol === 'http:' && local))
    throw Error('Use HTTPS ou um endereço HTTP de loopback para o MCP.')
  if (endpoint.username || endpoint.password || endpoint.href.includes('#'))
    throw Error('Informe a URL do MCP sem credenciais ou fragmento.')
  const names = [...new Set(tools.split(/[,\n]/).map(tool => tool.trim()).filter(Boolean))]
  if ((!names.length && tools.trim()) || names.some(name => !/^[a-zA-Z0-9_.-]{1,128}$/.test(name)))
    throw Error('Informe os nomes das ferramentas permitidas, separados por vírgula ou linha.')
  return { ...config, mcpUrl: url.trim(), mcpTools: names }
}

function isSettings(value: unknown): value is ResearchAgentSettings {
  if (!value || typeof value !== 'object') return false
  const s = value as Partial<ResearchAgentSettings>
  return isResearchAgent(s.config) && typeof s.config.mcpUrl === 'string' && Array.isArray(s.config.mcpTools) &&
    s.config.mcpTools.every(tool => typeof tool === 'string') &&
    [s.availability?.codex, s.availability?.claude].every(
      status => typeof status?.installed === 'boolean' && typeof status.authenticated === 'boolean',
    )
}

export async function requestAgentSettings(signal: AbortSignal, config?: ResearchAgentConfig) {
  const response = await fetch('/api/strategies/research/settings', {
    credentials: 'same-origin', cache: 'no-store', signal, method: config ? 'PATCH' : 'GET',
    ...(config && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(config) }),
  })
  const result = response.headers.get('Content-Type')?.includes('application/json') ? await response.json() : null
  if (!response.ok || !isSettings(result))
    throw Error(typeof result?.error === 'string' ? result.error : 'Não foi possível consultar a configuração de pesquisa.')
  return result
}
