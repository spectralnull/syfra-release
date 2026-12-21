import * as fs from 'node:fs/promises'
import type { IncomingMessage } from 'node:http'
import { endianness } from 'node:os'
import { afterEach, expect, it, vi } from 'vitest'
import { localPeerIsOwner } from './localPeer'

vi.mock('node:fs/promises', () => ({ readFile: vi.fn() }))
afterEach(() => vi.resetAllMocks())
const linux = it.runIf(process.platform === 'linux')
const owner = process.geteuid?.() ?? -1
const socket = (remoteAddress = '127.0.0.1', localAddress = '127.0.0.2') =>
  ({ remoteAddress, localAddress, remotePort: 49152, localPort: 5173, writable: true, destroyed: false }) as IncomingMessage['socket']
const ipv4 = (ip: number) => endianness() === 'LE' ? '0' + ip + '00007F' : '7F00000' + ip
const v4client = ipv4(1) + ':C000', v4server = ipv4(2) + ':1435'
function row(client: string, server: string, uid = owner, state = '01', inode = '123456') {
  return `  10: ${client} ${server} ${state} 00000000:00000000 00:00000000 00000000 ${uid} 0 ${inode}`
}
function tables(ipv4: string, ipv6 = '') {
  vi.mocked(fs.readFile).mockImplementation(async file => String(file).endsWith('tcp6') ? ipv6 : ipv4)
}

linux('matches the connected client UID, never the reversed server-side socket', async () => {
  const listenerOwner = row(v4server, v4client)
  tables([listenerOwner, row(v4client, v4server, owner + 1)].join('\n'))
  expect(await localPeerIsOwner(socket())).toBe(false)
  tables([listenerOwner, row(v4client, v4server)].join('\n'))
  expect(await localPeerIsOwner(socket())).toBe(true)
})

linux('matches native IPv6 and IPv4-mapped clients in either TCP table', async () => {
  const localhost = '000000000000000000000000' + (endianness() === 'LE' ? '01000000' : '00000001')
  tables('', row(localhost + ':C000', localhost + ':1435'))
  expect(await localPeerIsOwner(socket('::1', '::1'))).toBe(true)
  const prefix = endianness() === 'LE' ? '0000000000000000FFFF0000' : '00000000000000000000FFFF'
  tables('', row(prefix + v4client, prefix + v4server))
  expect(await localPeerIsOwner(socket('::ffff:127.0.0.1', '::ffff:7f00:2'))).toBe(true)
  tables(row(v4client, v4server))
  expect(await localPeerIsOwner(socket('::ffff:127.0.0.1', '::ffff:127.0.0.2'))).toBe(true)
})

linux('requires an unambiguous established socket and the full local/remote tuple', async () => {
  for (const content of [
    row(v4client, v4server, owner, '06'),
    row(v4client, v4server, owner, '01', '0'),
    row(v4client, v4server.replace('1435','1436')),
    row(v4client, ipv4(1) + ':1435'),
    row(v4client.replace('C000','C001'), v4server),
    row(ipv4(2) + ':C000', v4server),
    [row(v4client,v4server),row(v4client,v4server,owner+1)].join('\n'),
  ]) {
    tables(content)
    expect(await localPeerIsOwner(socket())).toBe(false)
  }
  vi.mocked(fs.readFile).mockRejectedValue(Object.assign(new Error(), { code: 'EACCES' }))
  expect(await localPeerIsOwner(socket())).toBe(false)
})

linux('checks live transport before and after looking up its owner', async () => {
  const pending = socket()
  vi.mocked(fs.readFile).mockImplementation(async () => {
    Object.assign(pending, { destroyed: true })
    return row(v4client, v4server)
  })
  expect(await localPeerIsOwner(pending)).toBe(false)
  vi.mocked(fs.readFile).mockClear()
  expect(await localPeerIsOwner(socket('192.0.2.1'))).toBe(false)
  expect(await localPeerIsOwner(socket('127.0.0.1', '::ffff:192.0.2.2'))).toBe(false)
  expect(fs.readFile).not.toHaveBeenCalled()
})
