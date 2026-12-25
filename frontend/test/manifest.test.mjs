import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { Script } from 'node:vm'

const root = new URL('../../src/auto_mas_maaend_adapter/ui/', import.meta.url)
const { pages } = JSON.parse(readFileSync(new URL('manifest.json', root), 'utf8'))

for (const [name, { web }] of Object.entries(pages)) {
  test(name, () => {
    const entries = web.entry
      ? [web.entry]
      : Object.values(web.components ?? {}).map(component => component.entry)
    assert.ok(entries.length > 0)
    for (const entry of entries) {
      const js = readFileSync(new URL(entry, root), 'utf8')
      assert.ok(js.includes('__AUTO_MAS_PLUGIN_MODULE__'))
      new Script(js, { filename: entry })
    }
    for (const style of web.styles) {
      const css = readFileSync(new URL(style, root), 'utf8')
      assert.ok(css.includes('data-plugin-id="maaend_adapter"'))
    }
  })
}
