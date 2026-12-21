// Build production assets and bundle the same four local bridges as vite.config.ts.
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'
import { join, resolve } from 'node:path'

const [source, output] = process.argv.slice(2)
const here = resolve(source, '..', 'app')
const from = createRequire(join(source, 'package.json'))
const { build } = await import(pathToFileURL(from.resolve('vite')))
const esbuild = from('esbuild')
const react = (await import(pathToFileURL(from.resolve('@vitejs/plugin-react')))).default

await build({
  root: source, mode: 'production', configFile: false, envDir: false,
  plugins: [react()], logLevel: 'warn',
  build: { outDir: join(output, 'web'), emptyOutDir: true, sourcemap: false },
})
await esbuild.build({
  entryPoints: [join(here, 'server.mjs')], outfile: join(output, 'server.mjs'),
  platform: 'node', format: 'esm', target: 'node22', bundle: true,
  alias: { syfra: resolve(source, 'src') },
  plugins: [{
    name: 'mac-session',
    setup(builder) {
      builder.onResolve({filter: /\/localPeer$/}, () => ({path: join(here, 'session.mjs')}))
    },
  }],
})
