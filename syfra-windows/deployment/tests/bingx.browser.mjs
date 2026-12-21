// Run from an extracted bundle. All network calls are intercepted locally.
import { readFile } from 'node:fs/promises'
import assert from 'node:assert/strict'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const browser = await chromium.launch({executablePath:process.env.CHROME_PATH, headless:true,
  args:['--disable-background-networking']})
try {
  const page=await browser.newPage({serviceWorkers:'block',viewport:{width:1440,height:950}})
  const errors=[], posts=[]
  page.on('pageerror',error=>errors.push(error.message))
  page.setDefaultTimeout(5000)
  await page.route('**/*',async route=>{
    const req=route.request(), path=new URL(req.url()).pathname
    if (!path.startsWith('/api/')) {
      if (!/^\/(assets\/[^/]+|fonts\/[^/]+|[^/]*)$/.test(path)) return route.abort()
      const file=path==='/'?'index.html':decodeURIComponent(path.slice(1))
      const contentType=file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':
        file.endsWith('.html')?'text/html':'application/octet-stream'
      return route.fulfill({body:await readFile('dist/'+file).catch(()=>Buffer.alloc(0)),contentType})
    }
    if (path==='/api/execution/accounts/bingx') {
      posts.push(req.postDataJSON())
      return route.fulfill({json:{accountId:'bx'+'a'.repeat(24)}})
    }
    if (path==='/api/execution') return route.fulfill({json:{
      paper:{activeWalletId:null,wallets:[],revision:0},
      live:{windowsBingx:true,signalVenue:'bybit',revision:0,workerHeartbeatMs:Date.now(),accounts:[]}
    }})
    return route.fulfill({status:503,json:{error:'fixture'}})
  })
  await page.goto('http://127.0.0.1:5377/#system')
  const button=name=>page.getByRole('button',{name,exact:true})
  await button('Settings').click()
  await button('Live · BingX').click()
  await page.getByText('Executor BingX ativo',{exact:true}).waitFor()
  assert.ok(await button('Live · Bybit').isDisabled())
  const environment=page.getByLabel('Ambiente de cadastro BingX')
  assert.equal(await environment.inputValue(),'mainnet')
  const key=page.getByLabel('API key da BingX'),secret=page.getByLabel('API secret da BingX')
  for (const value of ['vst','mainnet','vst']) {
    await key.fill('fixture-other')
    await environment.selectOption(value)
    assert.equal(await key.count(),1)
    assert.equal(await key.inputValue(),'')
  }
  await page.getByLabel('Apelido',{exact:true}).fill('Sim')
  await key.fill('fixture-key')
  await secret.fill('fixture-secret')
  for (const input of [key,secret]) assert.equal(await input.getAttribute('type'),'password')
  await button('Verificar e cadastrar em observação').click()
  await page.waitForTimeout(500)
  assert.equal(posts.length,1)
  assert.deepEqual(posts[0],{environment:'vst',alias:'Sim',apiKey:'fixture-key',apiSecret:'fixture-secret'})
  for (const input of [key,secret]) assert.equal(await input.inputValue(),'')
  assert.ok(!JSON.stringify(await page.evaluate(()=>({...localStorage,...sessionStorage}))).includes('fixture-'))
  assert.deepEqual(errors,[])
  console.log('PASS: BingX Settings, isolated Mainnet/VST forms, one simulated submission, no stored keys')
} finally { await browser.close() }
