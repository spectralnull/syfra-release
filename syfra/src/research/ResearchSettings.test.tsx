import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { agentFormConfig, requestAgentSettings } from './agentSettings'
import { ResearchAgentForm } from './ResearchSettings'
import type { ResearchAgent, ResearchAgentSettings } from './contract'

const custom: ResearchAgent = { provider: 'claude', model: '', mcpMode: 'custom' }
const settings: ResearchAgentSettings = {
  config: { ...custom, mcpUrl: 'http://127.0.0.1:9000/mcp', mcpTools: ['indicator', 'catalog'] },
  availability: { claude: { installed: true, authenticated: false }, codex: { installed: false, authenticated: false } },
}
afterEach(() => vi.unstubAllGlobals())

describe('research agent settings', () => {
  it('shows the configured agent, optional model, host credential and custom tools', () => {
    const markup = renderToStaticMarkup(<ResearchAgentForm settings={settings} saving={false} onSave={() => {}} />)
    expect(markup).toContain('value="claude" selected')
    expect(markup).toContain('Padrão do agente')
    expect(markup).toContain('Credencial ausente')
    expect(markup).toContain('value="http://127.0.0.1:9000/mcp"')
    expect(markup).toContain('indicator, catalog')
    const official = { ...settings, config: { ...settings.config, mcpMode: 'official' as const } }
    expect(renderToStaticMarkup(<ResearchAgentForm settings={official} saving onSave={() => {}} />)).not.toContain('URL do servidor MCP')
  })

  it('sends the selected tools and clears the external endpoint when disabled', () => {
    expect(agentFormConfig(custom, ' https://tools.example/mcp ', 'indicator, catalog\n indicator')).toEqual({
      ...custom, mcpUrl: 'https://tools.example/mcp', mcpTools: ['indicator', 'catalog'],
    })
    expect(agentFormConfig({ ...custom, mcpMode: 'none' }, settings.config.mcpUrl, 'indicator')).toMatchObject({
      mcpMode: 'none', mcpUrl: '', mcpTools: [],
    })
    expect(agentFormConfig(custom, 'https://example.org/mcp?project_ref=research', '').mcpTools).toEqual([])
    for (const url of ['https://key@example.org/mcp',
      'https://tools.example/mcp#fragment', 'http://public.example/mcp'])
      expect(() => agentFormConfig(custom, url, 'indicator')).toThrow()
    for (const tools of [',', '*', 'two tools'])
      expect(() => agentFormConfig(custom, settings.config.mcpUrl, tools)).toThrow()
  })

  it('reads and writes the local settings route independently of submission', async () => {
    const fetch = vi.fn(async () => Response.json(settings))
    vi.stubGlobal('fetch', fetch)
    const signal = new AbortController().signal
    expect(await requestAgentSettings(signal)).toEqual(settings)
    expect(await requestAgentSettings(signal, settings.config)).toEqual(settings)
    const endpoint = '/api/strategies/research/settings'
    expect(fetch).toHaveBeenNthCalledWith(1, endpoint, expect.objectContaining({ method: 'GET', signal }))
    expect(fetch).toHaveBeenNthCalledWith(2, endpoint, expect.objectContaining({
      method: 'PATCH', credentials: 'same-origin', body: JSON.stringify(settings.config),
    }))
    fetch.mockResolvedValueOnce(Response.json({ error: 'Ferramenta inválida.' }, { status: 400 }))
    await expect(requestAgentSettings(signal, settings.config)).rejects.toThrow('Ferramenta inválida.')
  })
})
