// The HTTP boundary authenticates each individual request before calling a bridge.
const owners = new WeakSet()
export function authenticated(req) { owners.add(req) }
export function localPeerIsOwner() { return false }
export function localOwnerBrowser(req) {
  return owners.has(req) && req.headers['sec-fetch-site'] === 'same-origin' &&
    req.headers.forwarded === undefined && req.headers['x-forwarded-for'] === undefined
}
