import test from 'node:test'
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {mkdtemp,writeFile,rm} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
process.env.ALGOMAKER_PYTHON = "/usr/bin/python3"
const {terminal} = await import(join(process.env.TEST_STAGE,'bundle/server.mjs'))
test('authenticated loopback server and Paper boundaries',async t => {
  const home=await mkdtemp(join(tmpdir(),'api-'))
  const token='Basic ' + Buffer.from('operator:fixture').toString('base64')
  await writeFile(join(home,'installation.json'),JSON.stringify({backend:'test',frontend:'test'}))
  await writeFile(join(home,'windows-status.json'),JSON.stringify({at:Date.now()/1000}))
  const server=terminal(home,home,home,{releaseId:'test',sources:{}},createHash('sha256').update(token).digest('hex'))
  await new Promise(ok=>server.listen(0,'127.0.0.1',ok))
  t.after(async()=>{server.close();await rm(home,{recursive:true})})
  const base='http://127.0.0.1:'+server.address().port
  const get=(url,headers={authorization:token})=>fetch(base+url,{headers})
  assert.equal((await get('/healthz',{})).status,200)
  assert.equal((await get('/',{})).status,401)
  assert.equal((await get('/api/windows')).status,200)
  assert.equal((await get('/api/windows',{authorization:token,origin:'https://example.org'})).status,403)
  assert.equal((await get('/api/windows',{authorization:token,'x-forwarded-for':'localhost'})).status,403)
  assert.equal((await get('/api/strategies/control',{authorization:token,'x-syfra-campaign-scope':'bybit/mainnet/foo'})).status,403)
  assert.equal((await get('/api/execution/accounts/bybit')).status,403)
  const register='/api/execution/accounts/bingx'
  assert.equal((await get(register)).status,403)
  await writeFile(join(home,'installation.json'),JSON.stringify({backend:'test',frontend:'test',bingx:true}))
  assert.equal((await get(register)).status,405)
  assert.equal((await get('/api/execution/accounts/bybit')).status,403)
  assert.equal((await get('/api/strategies/control',{authorization:token,'x-syfra-campaign-scope':'bingx/mainnet/bx'+'a'.repeat(24)})).status,403)
  const post=(path,body,headers={})=>fetch(base+path,{method:'POST',headers:{authorization:token,origin:base,
    'sec-fetch-site':'same-origin','content-type':'application/json',...headers},body:JSON.stringify(body)})
  assert.equal((await post(register,{}, {origin:'https://example.org'})).status,403)
  assert.equal((await post(register,{}, {'sec-fetch-site':'cross-site'})).status,403)
  assert.equal((await post(register+'?key=wrong',{})).status,409)
  assert.equal((await post(register,{payload:'x'.repeat(4200)})).status,413)
  const arm={requestId:'11111111-1111-4111-8111-111111111111',accountId:'demo',action:'arm',expectedRevision:0,policyRef:'0'.repeat(64)}
  assert.equal((await post('/api/execution',arm)).status,403)
  assert.equal((await post('/api/execution',arm,{'x-syfra-authorization':'wrong'})).status,403)
  await writeFile(join(home,'syfra-power.json'),JSON.stringify({phase:'off'}))
  assert.equal((await post(register,{})).status,409)
  assert.equal((await post('/api/execution',{...arm,action:'watch'})).status,409)
  assert.equal((await get('/%2e%2e%2fmanifest.json')).status,404)
  assert.equal((await fetch(base+'/api/syfra/power',{method:'POST',headers:{authorization:token,origin:base,'sec-fetch-site':'same-origin','content-type':'application/json'},body:'{}'})).status,400)
})
