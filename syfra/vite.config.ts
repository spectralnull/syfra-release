import { resolve } from 'node:path'
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import { accountBridge } from './src/account/bridge'
import { strategyBridge } from './src/strategies/data/bridge'
import { executionBridge } from './src/execution/bridge'
import { diagnosticsBridge } from './src/diagnostics/bridge'

export default defineConfig(({ mode }) => {
  const env: Record<string, string> = mode === 'test' ? {} : loadEnv(mode, process.cwd(), ['SYFRA_', 'ZUSTMME_'])
  const stateDir = resolve(
    env.SYFRA_STRATEGY_STATE_DIR || env.ZUSTMME_STATE_DIR || '../zustmme/.state',
  )
  const runtime = resolve(env.SYFRA_STRATEGY_RUNTIME_DIR || '../zustmme')
  const liveDir = resolve(env.SYFRA_EXECUTION_DIR || resolve(stateDir, 'live'))
  return {
    envDir: mode === 'test' ? false : undefined,
    server: {
      headers: { 'X-Frame-Options': 'DENY' },
      // Runtime data and test profiles can contain entire copies of the workspace.
      // The bridges read their own snapshots. HMR only needs project sources.
      watch: {
        ignored: [
          '**/.state/**', '**/.playwright/**', '**/.vite/**', '**/.ruff_cache/**',
          '**/__pycache__/**', '**/releases/**', '**/.codex/**', '**/.agents/**', '**/.aws/**',
        ],
      },
      fs: {
        deny: [
          '.env',
          '.env.*',
          '*.{crt,pem}',
          '**/.git/**',
          '**/.codex/**',
          '**/.claude/**',
          '**/.claude.json',
          '**/.mcp.json',
          '**/.credentials.json',
          '**/auth.json',
          '**/control.token',
          '**/accounts.json',
          '**/accounts-bybit.json',
          '**/.bybit-handoff.json',
          '**/*.sqlite3*',
          '**/*.env',
          stateDir + '/**',
          liveDir + '/**',
        ],
      },
    },
    preview: { headers: { 'X-Frame-Options': 'DENY' } },
    plugins: [
      react(),
      mode !== 'test' && diagnosticsBridge(stateDir, liveDir, runtime),
      accountBridge(),
      strategyBridge(stateDir, runtime, {
        executionDir: liveDir,
        executionPython: env.SYFRA_EXECUTION_PYTHON,
        codexHome: env.SYFRA_RESEARCH_CODEX_HOME,
        codexApiKey: env.SYFRA_RESEARCH_CODEX_API_KEY,
        claudeHome: env.SYFRA_RESEARCH_CLAUDE_HOME,
        claudeApiKey: env.SYFRA_RESEARCH_CLAUDE_API_KEY,
        claudeOauthToken: env.SYFRA_RESEARCH_CLAUDE_OAUTH_TOKEN,
        mcpUrl: env.SYFRA_RESEARCH_MCP_URL,
        mcpToken: env.SYFRA_RESEARCH_MCP_TOKEN,
        omexUrl: env.SYFRA_OMEX_URL,
      }),
      executionBridge(
        stateDir,
        runtime,
        liveDir,
        env.SYFRA_EXECUTION_CONTROL_TOKEN,
        env.SYFRA_EXECUTION_PYTHON,
      ),
    ],
  }
})
