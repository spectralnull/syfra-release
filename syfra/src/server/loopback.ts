import type { IncomingMessage } from 'node:http'
import { isIPv4 } from 'node:net'

function loopbackAddress(value: string) {
  if (value === '::1' || value === '[::1]') return true
  const ipv4 = value.replace(/^::ffff:/i, '')
  return isIPv4(ipv4) && ipv4.startsWith('127.')
}

/** Trust the socket peer, Host, and browser Origin together. Forwarded headers are ignored. */
export function localRequestAllowed(request: IncomingMessage, requireOrigin: boolean): boolean {
  const host = request.headers.host
  if (
    !loopbackAddress(request.socket.remoteAddress ?? '') ||
    !host ||
    !/^(?:localhost|\[::1\]|127(?:\.\d{1,3}){3})(?::\d{1,5})?$/i.test(host)
  )
    return false
  try {
    const protocol = 'encrypted' in request.socket && request.socket.encrypted ? 'https:' : 'http:'
    const local = new URL(protocol + '//' + host)
    if (local.hostname !== 'localhost' && !loopbackAddress(local.hostname)) return false
    const origin = request.headers.origin
    return origin === undefined ? !requireOrigin : origin === local.origin
  } catch {
    return false
  }
}
