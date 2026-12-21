// Portable desktop sessions serve the same read-only terminal as the installed SCM service.
import { fileURLToPath } from 'node:url'
import { createTerminal } from './server.mjs'

const bundle = fileURLToPath(new URL('../bundle/', import.meta.url))
const server = await createTerminal(bundle, {desktopMode:'portable'})
const finish = () => {
  server.close()
  server.closeAllConnections()
}
server.listen(0, '127.0.0.1', () => {
  process.stdout.write('http://127.0.0.1:' + server.address().port + '/\n')
  process.stdin.once('end', finish)
  process.stdin.once('error', finish)
  process.stdin.resume()
})
