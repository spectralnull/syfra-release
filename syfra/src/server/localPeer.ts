import { readFile } from 'node:fs/promises'
import type { IncomingMessage } from 'node:http'
import { isIPv4, isIPv6 } from 'node:net'
import { endianness } from 'node:os'

function loopbackBytes(address?: string): Buffer | undefined {
  if (!address) return
  if (isIPv4(address) && address.startsWith('127.')) return Buffer.from(address.split('.').map(Number))
  if (!isIPv6(address) || address.includes('%')) return
  const canonical = new URL(`http://[${address}]`).hostname
  if (canonical === '[::1]') return Buffer.from('00000000000000000000000000000001', 'hex')
  const mapped = /^\[::ffff:([0-9a-f]{1,4}):([0-9a-f]{1,4})\]$/.exec(canonical)
  if (!mapped) return
  const bytes = Buffer.from(mapped[1].padStart(4, '0') + mapped[2].padStart(4, '0'), 'hex')
  if (bytes[0] === 127) return bytes
}

function procEndpoint(address: Buffer, port: number, v6: boolean) {
  const bytes = v6 && address.length === 4
    ? Buffer.concat([Buffer.from('00000000000000000000ffff', 'hex'), address])
    : Buffer.from(address)
  // Linux prints each network-order 32-bit word as a native integer.
  if (endianness() === 'LE') bytes.swap32()
  return bytes.toString('hex').toUpperCase() + ':' + port.toString(16).toUpperCase().padStart(4, '0')
}

async function tableOwners(client: string, server: string, v6: boolean) {
  const file = v6 ? '/proc/self/net/tcp6' : '/proc/self/net/tcp'
  const owners: string[] = []
  let table: string
  try {
    table = await readFile(file, 'utf8')
  } catch (error) {
    // IPv4-only kernels omit tcp6.
    if (v6 && (error as NodeJS.ErrnoException).code === 'ENOENT') return owners
    throw error
  }
  for (const line of table.split('\n')) {
    const fields = line.trim().split(/\s+/)
    if (fields[1] === client && fields[2] === server && fields[3] === '01') {
      owners.push(/^[1-9]\d*$/.test(fields[9] ?? '') ? fields[7] : '')
    }
  }
  return owners
}

/** Authenticate the connecting user on the local Linux network namespace. */
export async function localPeerIsOwner(socket: IncomingMessage['socket']): Promise<boolean> {
  if (process.platform !== 'linux' || !process.geteuid || socket.destroyed || !socket.writable) return false
  const uid = process.geteuid()
  const { remoteAddress, remotePort, localAddress, localPort } = socket
  const client = loopbackBytes(remoteAddress), server = loopbackBytes(localAddress)
  if (!client || !server || !remotePort || !localPort || (remotePort === localPort && client.equals(server))) return false
  // An IPv4 peer may have connected using a dual-stack IPv6 socket. Match the
  // client endpoint first: the opposite row identifies the syfra listener's user.
  const families = client.length === 4 && server.length === 4 ? [false, true] : [true]
  try {
    const owners = (await Promise.all(families.map(v6 => tableOwners(
      procEndpoint(client, remotePort, v6), procEndpoint(server, localPort, v6), v6,
    )))).flat()
    return owners.length === 1 && owners[0] === String(uid) && !socket.destroyed && socket.writable
      && socket.remoteAddress === remoteAddress && socket.remotePort === remotePort
      && socket.localAddress === localAddress && socket.localPort === localPort
  } catch {
    return false
  }
}

export async function localOwnerBrowser(request: IncomingMessage, verifyPeer = localPeerIsOwner): Promise<boolean> {
  return request.headers['sec-fetch-site'] === 'same-origin' && request.headers.forwarded === undefined &&
    request.headers['x-forwarded-for'] === undefined && verifyPeer(request.socket)
}
