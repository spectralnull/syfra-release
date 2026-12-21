import { createHash } from 'node:crypto'
import { readWhatIf, WhatIfOverview } from './WhatIfReport'
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises'
import { resolve } from 'node:path'
import { gzipSync } from 'node:zlib'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, it, expect } from 'vitest'
import { isMiningSummary, MiningOverview, MiningDetail } from './MiningReport'
import { miningEvidence } from './miningServer'

const campaign = 'paper-1', symbol = 'BTCUSDT', planHash = 'c'.repeat(64)
const mining = {
  planHash, plan: { version: 'parametric@1', mode: 'full_mining', campaign,
    stages: { signals: 'AlgoMaker.compute_indicators', optimizer: 'Factory.grid', generator: null } },
  totals: { executed: 2, planned: 2, rejected: 1, eligible: 0, selected: 1, unavailable: 0 },
  contracts: [{ symbol, freeze: 'a'.repeat(64) }],
}
const details = {
  symbol, planHash, freeze: { parameters: { ema_period: 726 }, hash: 'a'.repeat(64) },
  periods: [{ parameters: { ema_period: 100 }, reasons: ['positive_windows'], medianPct: '-1.09',
    windows: [{ train: { returnPct: '0' }, validation: { fees: '1.25', funding: '-0.1', slippage: '0.22' } }] }],
  final: [{ parameters: { ema_period: 726 }, outcome: 'FAIL', pf: '1.18', drawdown: '11.07', trades: 23 }],
}

describe('Evidência de mineração', () => {
  it('distingue a seleção do resultado final e mostra os custos', () => {
    expect(isMiningSummary(mining)).toBe(true)
    expect(isMiningSummary({ ...mining, planHash: '' })).toBe(false)
    const html = renderToStaticMarkup(<><MiningOverview data={mining}/><MiningDetail data={details}/></>)
    const imported = renderToStaticMarkup(<MiningOverview data={{ ...mining,
      contracts: [{ symbol, selected: details.freeze.parameters, detail: details }] }} imported />)
    expect(imported).toContain('BTCUSDT · ema_period = 726')
    expect(imported).toContain('PF 1.18')
    for (const value of ['0 elegíveis Paper','1 reprovadas','Factory.grid','AlgoMaker.compute_indicators',
      'Seleção congelada','ema_period = 726','taxas 1.25','Janelas positivas insuficientes','PF 1.18','FAIL'])
      expect(html).toContain(value)
  })
  it('lê arquivo salvo, verifica a campanha, o símbolo e o congelamento', async () => {
    const root = await mkdtemp(resolve('mining-test-'))
    const file = resolve(root,'campaigns',campaign)
    try {
      await mkdir(resolve(file,'mining'), { recursive: true })
      await writeFile(resolve(file,'factory.json'), JSON.stringify({ campaign_id: campaign, mining }))
      const evidence = resolve(file,'mining',symbol+'.json.gz')
      await writeFile(evidence,gzipSync(JSON.stringify(details)))
      const query = new URLSearchParams({ campaign,symbol })
      expect((await miningEvidence(root,query)).body).toEqual(details)
      for (const q of [{ campaign:'../',symbol }, { campaign,symbol:'../BTCUSDT' }])
        expect((await miningEvidence(root,new URLSearchParams(q))).status).toBe(400)
      await writeFile(evidence,gzipSync(JSON.stringify({ ...details,freeze:{hash:'x'} })))
      expect((await miningEvidence(root,query)).status).toBe(404)
    } finally {
      await rm(root, { recursive:true, force:true })
    }
  })
})

describe('Provas WhatIf', () => {
  const version = 'whatif@1', sourceHash = 'a'.repeat(64), executor = 'Factory.closed_net'
  const rule = { removeCount:2,mode:'informative',minProfitFactor:1.3 }
  const proofsHash = createHash('sha256').update(JSON.stringify([planHash])).digest('hex')
  const summary = { version,sourceHash,campaign,contracts:[{symbol,evaluated:1,proofsHash}],
    tests:[{rule,executor,PASS:0,FAIL:1,INFO:0,UNAVAILABLE:0}] }
  const proof = { version,sourceHash,inputHash:planHash,resultHash:planHash,scope:'final_oos',trades:10,
    tests:[{rule,executor,version,removed:2,remaining:8,net:'-8.7',profitFactor:'0',status:'FAIL'}] }
  const strategy = { strategyId:'fixture',symbol,netProfitFactor:'1.7',whatIf:proof }

  it('mostra PF zero, modo e executor no arquivo da campanha e detecta troca de fonte', () => {
    const results = {whatIf:summary,approvedStrategies:[strategy]}
    const data = readWhatIf({campaignId:campaign,results})!
    const html = renderToStaticMarkup(<WhatIfOverview {...data}/>)
    for (const label of ['PF líquido 0','Abaixo do mínimo','PF original 1.7','informativa','exatamente 2',executor])
      expect(html).toContain(label)
    expect(() => readWhatIf({campaignId:'outra',results})).toThrow()
    expect(() => readWhatIf({campaignId:campaign,results:{...results,
      whatIfStrategies:[{...strategy,whatIf:{...proof,sourceHash:planHash}}]}})).toThrow()
  })

  it('separa a carteira de destino dos resultados individuais e mostra lacunas', () => {
    const destinationReplay = {status:'inconclusive', individualPass:2, gaps:['missing_or_invalid_execution_data'],
      portfolio:{trades:11, net:'12.3', profitFactor:'2.1', maxDrawdownPct:'1.5', peakSlots:4},
      members:[{strategy:'exemplo', symbol, trades:2, net:'1.23', profitFactor:'1.1', maxDrawdownPct:'3.7'}]}
    const data = readWhatIf({campaignId:campaign,results:{whatIf:summary, approvedStrategies:[strategy], destinationReplay}})!
    const html = renderToStaticMarkup(<WhatIfOverview {...data}/>)
    for (const label of ['Live bloqueado','missing_or_invalid_execution_data','11 operações','2 operações','1.23 USDT','12.3 USDT','PF original 1.7'])
      expect(html).toContain(label)
  })

  it('inclui reprovadas, recusa misturar campanhas ou consultar outro contrato', async () => {
    const root = await mkdtemp(resolve('whatif-test-'))
    const folder = resolve(root,'campaigns',campaign)
    const file = resolve(folder,'results',symbol+'.json')
    try {
      await mkdir(resolve(folder,'results'),{recursive:true})
      await writeFile(resolve(folder,'factory.json'),JSON.stringify({campaign_id:campaign,whatIf:summary}))
      const row = {campaign_id:campaign,symbol,strategies:[{symbol,campaign_id:campaign,
        strategy_id:'fixture',outcome:'FAIL',whatIf:proof,profit_factor:'1.7'}]}
      await writeFile(file,JSON.stringify(row))
      const query = new URLSearchParams({campaign,whatIf:'1',symbol})
      const {status,body} = await miningEvidence(root,query)
      expect(status).toBe(200)
      expect(body.strategies).toEqual([{...strategy,outcome:'FAIL'}])
      await writeFile(file,JSON.stringify({...row,campaign_id:'outra'}))
      expect((await miningEvidence(root,query)).status).toBe(404)
      query.set('symbol','ETHUSDT')
      expect((await miningEvidence(root,query)).status).toBe(404)
      query.append('whatIf','1')
      expect((await miningEvidence(root,query)).status).toBe(400)
    } finally {
      await rm(root,{recursive:true,force:true})
    }
  })
})
