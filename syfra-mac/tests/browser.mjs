// Optional Chromium rendering check. The real macOS view is WKWebView.
import assert from 'node:assert/strict'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
let secret = ''
for await (const chunk of process.stdin) secret += chunk
const origin = 'http://127.0.0.1:18474'
const browser = await chromium.launch({executablePath:process.env.CHROME_PATH,headless:true,
  args:['--disable-background-networking','--disable-sync','--disable-default-apps']})
try {
  const context = await browser.newContext({viewport:{width:1400,height:850}})
  const page = await context.newPage()
  const errors = []
  page.on('pageerror',e=>errors.push(e.message))
  await context.route('**/*',r => r.request().url().startsWith(origin + '/') ? r.continue() : r.abort())
  await context.addCookies([{name:'syfra_mac',value:secret,url:origin,httpOnly:true}])
  await page.goto(origin + '/#research/actions')
  await page.getByText('Factory',{exact:true}).first().waitFor({timeout:15000})
  await page.getByText('Monitor',{exact:true}).first().waitFor({timeout:15000})
  await page.goto(origin + '/#market')
  await page.getByText('Workspace',{exact:true}).first().waitFor({timeout:5000})
  await page.goto(origin + '/#research/actions')
  await page.getByText('Factory',{exact:true}).first().waitFor({timeout:5000})
  assert.equal(await page.evaluate(()=>document.cookie.includes('syfra_mac')),false)
  assert.equal(await page.evaluate(async()=> (await fetch('/api/execution')).status),200)
  assert.equal(await page.evaluate(async()=> (await fetch('/api/syfra/power',{
    method:'POST',headers:{'Content-Type':'application/json'},body:'{}'})).status),400)
  assert.deepEqual(errors,[])
} finally { await browser.close() }
