import { useEffect, useRef, useState, type FormEvent } from 'react'
import type { ResearchAgent, ResearchAgentConfig, ResearchAgentSettings } from './contract'
import { agentFormConfig, mcpLabels, providerLabels, requestAgentSettings } from './agentSettings'

export function ResearchAgentForm({ settings, saving, onSave }: {
  settings: ResearchAgentSettings
  saving: boolean
  onSave: (config: ResearchAgentConfig) => void
}) {
  const saved = settings.config
  const [provider, setProvider] = useState(saved.provider)
  const [model, setModel] = useState(saved.model)
  const [mode, setMode] = useState(saved.mcpMode)
  const [url, setUrl] = useState(saved.mcpUrl)
  const [tools, setTools] = useState(saved.mcpTools.join(', '))
  const [error, setError] = useState('')
  const { installed, authenticated } = settings.availability[provider]
  const custom = mode === 'custom'
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    try {
      onSave(agentFormConfig({ provider, model, mcpMode: mode }, url, tools))
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Revise a configuração do agente.')
    }
  }
  return (
    <form onSubmit={save} onChange={() => setError('')} autoComplete="off">
      <fieldset disabled={saving} className="research-agent-fields">
        <div className="ticket-pair">
          <label>Agente
            <select value={provider} onChange={event => {
              const next = event.currentTarget.value as ResearchAgent['provider']
              setProvider(next)
              setModel(next === saved.provider ? saved.model : '')
            }}>
              <option value="codex">{providerLabels.codex}</option>
              <option value="claude">{providerLabels.claude}</option>
            </select>
          </label>
          <label>Modelo opcional
            <input value={model} maxLength={128} onChange={event => setModel(event.currentTarget.value)}
              placeholder="Padrão do agente" spellCheck={false} />
          </label>
        </div>
        <p className="settings-connection" data-connected={installed && authenticated}>
          {installed ? 'CLI instalado' : 'CLI ausente'} · {authenticated ? 'Credencial configurada' : 'Credencial ausente'}
        </p>
        {!installed && <p>Instale o CLI do {providerLabels[provider]} no computador que executa o syfra.</p>}
        {!authenticated && <p>Faça login no {providerLabels[provider]} nesse computador ou configure
          {' '}<code>{provider === 'codex' ? 'SYFRA_RESEARCH_CODEX_API_KEY' : 'SYFRA_RESEARCH_CLAUDE_API_KEY'}</code> no ambiente do syfra.</p>}
        <label>MCP de pesquisa
          <select value={mode} onChange={event => setMode(event.currentTarget.value as ResearchAgent['mcpMode'])}>
            <option value="official">{mcpLabels.official}</option>
            <option value="none">{mcpLabels.none}</option>
            <option value="custom">{mcpLabels.custom}</option>
          </select>
        </label>
        {custom && <>
          <label>URL do servidor MCP
            <input type="url" required maxLength={2048} pattern="https?://.+" value={url} placeholder="https://servidor/mcp"
              spellCheck={false} onChange={event => setUrl(event.currentTarget.value)} />
          </label>
          <p>Use HTTPS ou HTTP local. Credenciais do MCP são configuradas no host.</p>
          <label>Ferramentas permitidas (opcional)
            <textarea rows={2} value={tools} placeholder="Nomes separados por vírgula ou linha"
              spellCheck={false} onChange={event => setTools(event.currentTarget.value)} />
          </label>
          <p>Deixe em branco para permitir todas as ferramentas desse servidor na pesquisa.</p>
        </>}
        {error && <p className="account-message error" role="alert">{error}</p>}
        <button type="submit" className="st-action st-action-accent">
          {saving ? 'Salvando…' : 'Salvar para novas pesquisas'}
        </button>
      </fieldset>
    </form>
  )
}

function SettingsPanel() {
  const [settings, setSettings] = useState<ResearchAgentSettings | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const request = useRef<AbortController | null>(null)
  async function update(config?: ResearchAgentConfig) {
    request.current?.abort()
    const ctl = new AbortController()
    request.current = ctl
    setSaving(!!config)
    setError('')
    setSaved(false)
    try {
      const result = await requestAgentSettings(ctl.signal, config)
      if (ctl.signal.aborted) return
      setSettings(result)
      setSaved(!!config)
    } catch (failure) {
      if (!ctl.signal.aborted) setError(failure instanceof Error ? failure.message : 'Falha na configuração de pesquisa.')
    } finally {
      if (!ctl.signal.aborted) setSaving(false)
    }
  }
  useEffect(() => {
    void update()
    return () => request.current?.abort()
  }, [])
  return <div className="account-settings" onChange={() => { setSaved(false); setError('') }}>
    {settings ? <ResearchAgentForm key={JSON.stringify(settings.config)} settings={settings} saving={saving}
      onSave={config => void update(config)} /> : !error && <span role="status">Consultando configuração…</span>}
    {error && <p className="account-message error" role="alert">{error}</p>}
    {error && !settings && <button className="st-action" onClick={() => void update()}>Tentar novamente</button>}
    {saved && <p className="account-message" role="status">Configuração de pesquisa salva.</p>}
  </div>
}

export function ResearchSettings({ initiallyOpen = false }: { initiallyOpen?: boolean }) {
  const [open, setOpen] = useState(initiallyOpen)
  return <details className="settings-disclosure" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>/pesquisa · Agente e MCP</summary>
    {open && <SettingsPanel />}
  </details>
}
