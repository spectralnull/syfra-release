import { copyFile, mkdir, mkdtemp, readFile, rename, rm, rmdir, stat } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { parseArgs } from 'node:util'

const here = dirname(fileURLToPath(import.meta.url))
const { values } = parseArgs({ options: { source: { type: 'string' }, out: { type: 'string' } } })
if (!values.source || !values.out) throw Error('Uso: node terminal/build.mjs --source <syfra> --out <novo-diretorio>')
const source = resolve(values.source)
const out = resolve(values.out)
const requireFromSource = createRequire(join(source, 'package.json'))
const vite = await import(pathToFileURL(requireFromSource.resolve('vite')).href)
const esbuild = requireFromSource('esbuild')
const staticFiles = [
  'Silver serpent emblem on transparent background.png',
  'fonts/FiraCode-Regular.ttf',
  'fonts/FiraCode-SemiBold.ttf',
  'fonts/LICENSE',
]

await mkdir(dirname(out), { recursive: true })
await mkdir(out) // Refuse an existing installation, release or data directory.
const stage = await mkdtemp(join(dirname(out), '.terminal-build-'))
let installed = false
try {
  const site = join(stage, 'dist')
  const publicDir = join(stage, 'public')
  await mkdir(join(publicDir, 'fonts'), { recursive: true })
  for (const file of staticFiles) await copyFile(join(source, 'public', file), join(publicDir, file))
  await copyFile(join(here, 'windows.css'), join(publicDir, 'windows.css'))
  await vite.build({
    root: source,
    configFile: false,
    envDir: false,
    envFile: false,
    envPrefix: [],
    cacheDir: join(stage, 'vite-cache'),
    publicDir,
    plugins: [{
      name: 'syfra-windows-observation',
      transformIndexHtml: {
        order: 'post',
        handler: () => [
          { tag: 'link', attrs: { rel: 'stylesheet', href: '/windows.css' }, injectTo: 'head' },
          {
            tag: 'aside', attrs: { class: 'windows-status', 'aria-label': 'Estado do terminal' },
            children: [
              { tag: 'span', children: 'Windows · Observação' },
              { tag: 'details', children: [
                { tag: 'summary', children: 'Abrir 3:flow da campanha' },
                { tag: 'p', children: 'No syfra.exe, selecione Abrir 3:flow. Pelo PowerShell, informe o destino e os caminhos da instalação.' },
                { tag: 'code', children: " .\\Open-Syfra.ps1 -MonitorScope 'paper' -StateDirectory 'C:\\SyfraRuntime\\state' -PythonPath 'C:\\SyfraRuntime\\venv\\Scripts\\python.exe'" },
                { tag: 'p', children: 'Destinos aceitos: paper, bingx/mainnet/ID e bybit/mainnet/ID.' },
              ] },
            ],
            injectTo: 'body-prepend',
          },
        ],
      },
    }],
    build: { outDir: site, emptyOutDir: false, sourcemap: false },
  })
  await esbuild.build({
    absWorkingDir: source,
    stdin: {
      contents: await readFile(join(here, 'observation.ts'), 'utf8'),
      resolveDir: source,
      sourcefile: 'syfra-windows/terminal/observation.ts',
      loader: 'ts',
    },
    alias: { '@syfra': join(source, 'src') },
    platform: 'node',
    format: 'esm',
    bundle: true,
    target: 'node26',
    outfile: join(stage, 'bridges.mjs'),
    sourcemap: false,
    legalComments: 'inline',
  })
  const monitor = join(stage, 'monitor')
  await mkdir(monitor)
  await esbuild.build({
    absWorkingDir: source,
    entryPoints: [join(here, 'monitor-session.tsx')],
    alias: { '@syfra': join(source, 'src') },
    nodePaths: [dirname(dirname(requireFromSource.resolve('react/package.json')))],
    external: ['/fonts/*'],
    platform: 'browser',
    format: 'esm',
    target: 'es2022',
    jsx: 'automatic',
    define: { 'process.env.NODE_ENV': '"production"' },
    bundle: true,
    minify: true,
    outfile: join(monitor, 'monitor.js'),
  })
  await copyFile(join(here, 'monitor-session.html'), join(monitor, 'index.html'))
  await stat(join(site, 'index.html'))
  await rename(site, join(out, 'dist'))
  await rename(join(stage, 'bridges.mjs'), join(out, 'bridges.mjs'))
  await rename(monitor, join(out, 'monitor'))
  installed = true
  console.log('Terminal Windows preparado em ' + out)
} finally {
  await rm(stage, { recursive: true, force: true })
  if (!installed) {
    // A finished dist may exist if publishing the bridge failed. This output belongs to this build.
    await rm(join(out, 'dist'), { recursive: true, force: true })
    await rm(join(out, 'bridges.mjs'), { force: true })
    await rm(join(out, 'monitor'), { recursive: true, force: true })
    await rmdir(out)
  }
}
