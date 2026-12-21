import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { StrategyOrb } from './StrategyOrb'
import { readFileSync } from 'node:fs'

const styles = readFileSync(new URL('./visual.css', import.meta.url), 'utf8')

it.each(['still', 'mining', 'coasting'] as const)('keeps the %s canvas visible and keyboard accessible', mode => {
  const html = renderToStaticMarkup(<StrategyOrb mode={mode} sourceRef={{ current: null }} />)
  expect(html).toContain(`data-orbit-mode="${mode}"`)
  expect(html).toMatch(/tabindex="0"/i)
  expect(html).toContain('aria-label="Factory strategy orbit"')
  expect(html).toContain('aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown Home"')
  expect(styles).toMatch(/\.strategy-orb:focus-visible\s*\{[^}]*outline:\s*[1-9]/)
  const rule = styles.match(/\.strategy-orb\s*\{([^}]*)\}/)?.[1]
  expect(rule).toContain('display: block')
  expect(rule).toMatch(/width:\s*100%/)
  expect(rule).toMatch(/height:\s*100%/)
  expect(rule).not.toMatch(/visibility:\s*hidden|opacity:\s*0\s*;/)
})
