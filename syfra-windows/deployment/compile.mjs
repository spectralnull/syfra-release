import { createRequire } from 'node:module'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
const [source, entry, output] = process.argv.slice(2)
const { build } = createRequire(resolve(source, 'package.json'))('esbuild')
await build({
  absWorkingDir: source,
  entryPoints: [entry], outfile: output, platform: 'node', target: 'node22',
  format: 'esm', bundle: true, alias: { syfra: resolve(source, 'src') },
  plugins: [{
    name: 'windows-host',
    setup(b) {
      b.onResolve({ filter: /\/localPeer$/ }, () => ({ path: resolve(entry, '../peer.mjs') }))
      b.onLoad({ filter: /\.ts$/ }, async ({path}) => ({
        loader: 'ts', contents: (await readFile(path, 'utf8')).replaceAll("'python3'", 'process.env.ALGOMAKER_PYTHON')
      }))
    },
  }],
})
