import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { AlgoMakerLicenseSettings, requestAlgoMakerLicense } from './AlgoMakerLicenseSettings'

const path = '/api/strategies/research/databanks/license'
const signal = new AbortController().signal
const state = { active: true, plan: 'PRO', expiresAt: null, canExportAlg: true }
afterEach(() => vi.unstubAllGlobals())

it('shows the global license setting with the form closed initially', () => {
  const html = renderToStaticMarkup(<AlgoMakerLicenseSettings />)
  expect(html).toContain('<summary>Licença do AlgoMaker</summary>')
  expect(html).not.toContain('type="password"')
})

it('sends the key only in the activation body and reads the published export permission separately', async () => {
  const key = 'chave-simulada-para-teste'
  const inactive = { active: false, plan: null, expiresAt: null, canExportAlg: false }
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json(inactive))
    .mockResolvedValueOnce(Response.json({ ...state, privateData: 'ignorar' }))
  vi.stubGlobal('fetch', fetch)
  expect(await requestAlgoMakerLicense(signal)).toEqual(inactive)
  expect(await requestAlgoMakerLicense(signal, key)).toEqual(state)
  expect(fetch.mock.calls[0]).toEqual([path, { method: 'GET', cache: 'no-store', credentials: 'same-origin', signal }])
  expect(fetch.mock.calls[1]).toEqual([path, {
    method: 'POST', cache: 'no-store', credentials: 'same-origin', signal,
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ licenseKey: key }),
  }])
})

it('handles rejected keys and unknown status without displaying the submitted key', async () => {
  const key = 'simulada-recusada'
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ error: 'A licença foi recusada pelo AlgoMaker.' }, { status: 422 }))
    .mockResolvedValueOnce(Response.json({ error: 'Falhou ' + key }, { status: 422 }))
    .mockResolvedValueOnce(Response.json({ active: true, canExportAlg: 'yes' }))
  vi.stubGlobal('fetch', fetch)
  await expect(requestAlgoMakerLicense(signal, key)).rejects.toThrow('A licença foi recusada pelo AlgoMaker.')
  await expect(requestAlgoMakerLicense(signal, key)).rejects.toThrow('Falha ao consultar a licença do AlgoMaker.')
  await expect(requestAlgoMakerLicense(signal)).rejects.toThrow('estado de licença inválido')
})
