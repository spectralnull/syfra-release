// Local component harness. Neither path reaches an account, Databank or active service.
import { strict as assert } from 'node:assert'
import { build } from 'esbuild'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const source = `
import { createRoot } from 'react-dom/client'
import { DatabankPortfolio, PortfolioReader } from './src/research/DatabankPortfolio'
createRoot(document.getElementById('root')).render(<><DatabankPortfolio record={{bankId:'fixture',recordId:'unit'}} /><PortfolioReader panel="signals" /></>)
`
const bundle = await build({
  stdin: { contents: source, loader: 'tsx', resolveDir: process.cwd() },
  jsx: 'automatic',
  bundle: true,
  outfile: 'component.js',
  write: false,
  define: { 'process.env.NODE_ENV': '"production"' },
})
const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH,
  headless: true,
  args: ['--disable-background-networking'],
})
try {
  const page = await browser.newPage()
  const errors = []
  page.on('pageerror', (e) => errors.push(String(e)))
  const m = {
    index: 0,
    key: 'unit',
    symbol: 'TESTUSDT',
    interval: '30m',
    name: 'Example',
    issues: [],
    costs: {},
    execution: 'maker',
  }
  const preview = {
    bankId: 'fixture',
    recordId: 'unit',
    revision: 'a'.repeat(64),
    members: [m],
    issues: [],
    name: 'Demo',
    start: 1,
    end: 1000000000,
    engine: 'fixture',
    policy: { exclude: [], workers: 1, capital: 100, reference: 100, sizing: 'original' },
  }
  let starts = 0
  let receipt
  await page.route('**/*', (route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    if (path === '/') return route.fulfill({ contentType: 'text/html', body: '<div id="root"></div>' })
    if (path.endsWith('/portfolio')) {
      const data = req.postDataJSON()
      if (data.op === 'revision') assert.equal(data.revision, preview.revision)
      else {
        assert.equal(data.op, 'preview')
        assert.equal(data.policy.paperFeed, 'bybit-public')
      }
      return route.fulfill({ json: preview })
    }
    if (receipt && path.endsWith('/tests/' + receipt.requestId)) {
      assert.equal(req.method(), 'GET')
      return route.fulfill({ json: receipt })
    }
    if (path.endsWith('/records/unit/tests')) {
      starts++
      const data = req.postDataJSON()
      assert.equal(data.revision, preview.revision)
      receipt = {
        ...preview,
        requestId: data.requestId,
        period: { revision: data.revision },
        status: 'partial',
        results: [],
        total: 1,
        processed: 1,
        report: { approval: ['Histórico incompleto.'], live: 'Bloqueado' },
      }
      return route.fulfill({ json: receipt })
    }
    return route.abort()
  })
  page.setDefaultTimeout(5000)
  await page.goto('https://review.test/')
  await page.addScriptTag({ content: bundle.outputFiles[0].text })
  await page.getByText('Criar campanha', { exact: false }).click()
  await page.getByLabel(/Coletar LAST/).check()
  const click = (name) => page.getByRole('button', { name, exact: true }).click()
  await click('Verificar compatibilidade')
  await click('Backtest')
  await click('Cancelar')
  assert.equal(starts, 0)
  await click('Backtest')
  await click('Confirmar')
  await page.getByText('Histórico incompleto.').waitFor()
  assert.equal(starts, 1)
  assert.equal(
    await page.getByRole('button', { name: /Monitor Paper|Solicitar autorização Live/ }).count(),
    0,
  )
  await click('Consultar carteira .alg isolada')
  await click('Consultar recibo')
  const dialog = page.getByRole('dialog')
  await dialog.getByText('Histórico incompleto.').waitFor()
  await dialog.getByText(/Demo · Histórico/).waitFor()
  await click('Fechar')
  assert.equal(starts, 1)
  assert.deepEqual(errors, [])
  console.log('OK · prévia, cancelar, confirmação única, bloqueio de promoção, recibo isolado')
} finally {
  await browser.close()
}
