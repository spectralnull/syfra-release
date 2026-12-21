import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { dirname, join } from 'node:path'
import { createInterface } from 'node:readline'
import test from 'node:test'

const bundle = process.env.SYFRA_TEST_BUNDLE
test('portable launcher binds a private port, serves observation and closes with the desktop', { skip: !bundle, timeout: 12000 }, async t => {
  const child = spawn(process.execPath, [join(dirname(bundle), 'terminal', 'desktop-terminal.mjs')], { stdio: ['pipe','pipe','pipe'] })
  t.after(() => { if (child.exitCode === null && child.signalCode === null) child.kill() })
  const ended = once(child, 'exit')
  const lines = createInterface({ input:child.stdout })
  try {
    const [url] = await Promise.race([once(lines, 'line'), ended.then(([code]) => { throw Error('Desktop terminal exited: '+code) })])
    assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/$/)
    const html = await (await fetch(url)).text()
    assert.match(html, /<meta name="syfra-windows-research" content="portable">/)
    const status = await (await fetch(new URL('/api/windows/status', url))).json()
    assert.equal(status.mode, 'observation')
    assert.equal(status.tradingEnabled, false)
    const denied=await fetch(new URL('/api/strategies/control',url), {method:'POST',body:'{}'})
    assert.equal(denied.status,405)
    child.stdin.end()
    assert.deepEqual(await ended,[0,null])
    await assert.rejects(fetch(url))
  } finally { lines.close() }
})
