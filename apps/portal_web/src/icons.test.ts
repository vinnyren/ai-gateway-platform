import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

import { describe, expect, it } from 'vitest'

describe('bundled icons', () => {
  it('cover every icon the components reference', () => {
    const script = fileURLToPath(new URL('../scripts/icons.mjs', import.meta.url))
    // 有缺失或文件过期时退出码非零，execFileSync 抛错
    expect(() => execFileSync('node', [script, '--check'], { stdio: 'pipe' })).not.toThrow()
  })
})
