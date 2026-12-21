import test from 'node:test'
import assert from 'node:assert/strict'
import { once } from 'node:events'
import { operatorTerminal } from './monitor-host.mjs'

const bundle=process.env.SYFRA_TEST_BUNDLE
for (const scope of ['paper', 'bybit/mainnet/one', 'bingx/mainnet/two']) {
  test('native operator session is scoped and single use: '+scope, {skip:!bundle}, async t=>{
    const calls=[]
    let now=1000
    const {server,ticket}=await operatorTerminal({bundle,scope,now:()=>now,control:async (command,operation)=>{
      calls.push([operation,command])
      return command?{status:202,body:{accepted:true}}:{status:200,body:{available:false}}
    }})
    server.listen(0,'127.0.0.1')
    await once(server,'listening')
    t.after(()=>{server.close();server.closeAllConnections()})
    const url='http://127.0.0.1:'+server.address().port
    const post=(path,body,headers={})=>fetch(url+path,{method:'POST',body:JSON.stringify(body),
      headers:{'content-type':'application/json',Origin:url,...headers}})
    const path='/api/strategies/control'
    assert.equal((await fetch(url+'/')).status,200)
    assert.equal((await fetch(url+path)).status,403)
    assert.equal((await post('/api/session',{ticket},{Origin:'https://example.com'})).status,403)
    const grants=await Promise.all([post('/api/session',{ticket}),post('/api/session',{ticket})])
    assert.deepEqual(grants.map(r=>r.status).sort(),[200,403])
    const session=await grants.find(r=>r.ok).json()
    assert.equal(session.scope,scope)
    const headers={'x-syfra-session':session.session,'x-syfra-campaign-scope':scope}
    assert.equal((await fetch(url+path,{headers})).status,200)
    const wrongScope=await post(path,{action:'pause-monitor'},{...headers,'x-syfra-campaign-scope':'bingx/mainnet/other'})
    assert.equal(wrongScope.status,403)
    assert.equal(wrongScope.headers.get('x-syfra-session-state'),null)
    assert.equal((await post(path,{action:'reset'},headers)).status,400)
    const financialRead=url + (scope==='paper'?'/api/strategies/portfolio':'/api/execution')
    const operation=scope==='paper'?'portfolio':'execution'
    assert.equal((await post('/api/execution',{action:'start'},headers)).status,scope==='paper'?404:405)
    assert.equal((await fetch(financialRead+'?account=somebody-else',{headers})).status,400)
    assert.equal((await fetch(financialRead,{headers:{'x-syfra-campaign-scope':scope}})).status,403)
    assert.equal((await fetch(financialRead,{headers:{...headers,'x-syfra-campaign-scope':'other'}})).status,403)
    if (scope!=='paper') assert.equal((await fetch(financialRead+'?scope=live',{headers})).status,200)
    assert.equal((await fetch(url+'/api/strategies/portfolio',{headers})).status,scope==='paper'?200:404)
    assert.equal((await post('/api/strategies/portfolio',{},headers)).status,scope==='paper'?405:404)
    assert.equal((await post(path,{action:'pause-monitor'},headers)).status,202)
    assert.deepEqual(calls,[['status',undefined],[operation,undefined],['command',{action:'pause-monitor'}]])
    now+=31*60_000
    const expired=await post(path,{action:'resume-monitor'},headers)
    assert.equal(expired.status,403)
    assert.equal(expired.headers.get('x-syfra-session-state'),'expired')
  })
}

test('signal tape uses the account session for page cursors, incremental reads and details', {skip:!bundle}, async t=>{
  const scope='bingx/mainnet/desk'
  const generation='a'.repeat(64), id='f'.repeat(64)
  const events=Array.from({length:101},(_,i)=>({id:String(i+1),barEnd:1001+i,ordinal:i+1}))
  const calls=[]
  const {server,ticket}=await operatorTerminal({bundle,scope,control:async (query,operation)=>{
    calls.push({query,operation})
    if(operation==='signal-detail') return {status:404,body:{error:'Avaliação ausente.'}}
    return {status:200,body:{status:'ready',campaignId:'campaign',heartbeatAt:1710,
      events:query.before?[]:query.checkpoint?[]:events,generation,highWater:101,
      checkpoint:{head:101},unchanged:!!query.checkpoint}}
  }})
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  t.after(()=>{server.close();server.closeAllConnections()})
  const url='http://127.0.0.1:'+server.address().port
  const response=await fetch(url+'/api/session',{method:'POST',headers:{origin:url,'content-type':'application/json'},
    body:JSON.stringify({ticket})})
  const {session}=await response.json()
  const headers={'x-syfra-session':session,'x-syfra-campaign-scope':scope}
  const path=url+'/api/strategies/signals'
  assert.equal((await fetch(path+'?view=detected')).status,403)
  for(const query of ['?view=unexpected','?cursor=invalid','?view=detected&view=evaluations','?account=desk']){
    assert.equal((await fetch(path+query,{headers})).status,400)
  }
  const detail=new URLSearchParams({id,campaign:'campaign',symbol:'BTCUSDT',barEnd:'2345',entryKey:'abc',
    venue:'bingx',account:'another'})
  assert.equal((await fetch(path+'/detail?'+detail,{headers})).status,409)
  detail.set('venue','bybit')
  detail.set('account','desk')
  assert.equal((await fetch(path+'/detail?'+detail,{headers})).status,409)
  assert.equal(calls.length,0)

  const head=await (await fetch(path+'?view=evaluations',{headers})).json()
  assert.equal(head.events.length,100)
  assert.equal(head.events[0].id,'101')
  assert.equal('ordinal' in head.events[0],false)
  assert.ok(head.nextCursor)
  const refresh=await (await fetch(path+'?view=evaluations',{headers})).json()
  assert.deepEqual(refresh,head)
  assert.deepEqual(calls[1].query.checkpoint,{head:101})
  const params=new URLSearchParams({view:'evaluations',cursor:head.nextCursor,campaign:'campaign'})
  const archive=await (await fetch(path+'?'+params,{headers})).json()
  assert.deepEqual(archive.events,[])
  assert.deepEqual(calls[2].query.before,{generation,stamp:1002,ordinal:2,highWater:101})
  params.set('campaign','previous-campaign')
  assert.equal((await (await fetch(path+'?'+params,{headers})).json()).cursorExpired,true)
  detail.set('venue','bingx')
  assert.equal((await fetch(path+'/detail?'+detail,{headers})).status,404)
  const last=calls.at(-1)
  assert.equal(last.operation,'signal-detail')
  assert.equal(last.query.account,'desk')
  assert.equal(last.query.barEnd,2345)
})
