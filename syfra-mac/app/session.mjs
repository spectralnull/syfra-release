import { randomBytes, timingSafeEqual } from 'node:crypto'
import { AsyncLocalStorage } from 'node:async_hooks'

const owner = new AsyncLocalStorage()
export function session(port) {
  const secret = randomBytes(32).toString('hex')
  const proof = randomBytes(32).toString('hex')
  const host = '127.0.0.1:' + port
  function authorize(req, res, handle) {
    const h = req.headers
    const deny = () => { res.writeHead(403); res.end() }
    if (req.socket.remoteAddress !== '127.0.0.1' || h.host !== host ||
        h.forwarded !== undefined || h['x-forwarded-for'] !== undefined ||
        (h.origin !== undefined && h.origin !== 'http://' + host) ||
        !['GET', 'HEAD', 'POST'].includes(req.method) ||
        (req.method === 'POST' && (h.origin !== 'http://' + host || h['sec-fetch-site'] !== 'same-origin'))) {
      return deny()
    }
    // The app checks this independent nonce against the private launch receipt before sending a cookie.
    if (req.method === 'GET' && req.url === '/_syfra/ready') {
      res.setHeader('Cache-Control', 'no-store')
      return res.end(proof)
    }
    const cookies = (h.cookie || '').split(';').map(s => s.trim()).filter(s => s.startsWith('syfra_mac='))
    const value = Buffer.from(cookies[0]?.slice(10) || '')
    if (cookies.length !== 1 || value.length !== 64 || !timingSafeEqual(value, Buffer.from(secret))) return deny()
    delete h.cookie
    return owner.run(req.socket, handle)
  }
  return { secret, proof, authorize }
}

// Scope ownership to the authenticated HTTP request, even with reused TCP connections.
export async function localPeerIsOwner(socket) {
  return !!socket && socket === owner.getStore() && socket.writable && !socket.destroyed
}
export async function localOwnerBrowser(req, verifyPeer = localPeerIsOwner) {
  return req.headers['sec-fetch-site'] === 'same-origin' && req.headers.forwarded === undefined &&
    req.headers['x-forwarded-for'] === undefined && verifyPeer(req.socket)
}
