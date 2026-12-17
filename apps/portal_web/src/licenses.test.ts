import { describe, expect, it } from 'vitest'

import { filterComponents } from './licenses'
import type { LicenseComponent } from './licenses'

const items: LicenseComponent[] = [
  { ecosystem: 'PyPI', name: 'litellm', version: '1.0', license: 'MIT', texts: [] },
  { ecosystem: 'npm', name: 'vue', version: '3.5', license: 'MIT', texts: [] },
  { ecosystem: 'PyPI', name: 'certifi', version: '1', license: 'MPL-2.0', texts: [] }
]

describe('filterComponents', () => {
  it('filters by ecosystem and keyword over name and license', () => {
    expect(filterComponents(items, '', 'all')).toHaveLength(3)
    expect(filterComponents(items, '', 'npm').map(c => c.name)).toEqual(['vue'])
    expect(filterComponents(items, ' mit ', 'all').map(c => c.name)).toEqual(['litellm', 'vue'])
    expect(filterComponents(items, 'CERT', 'PyPI').map(c => c.name)).toEqual(['certifi'])
    expect(filterComponents(items, 'mpl', 'npm')).toEqual([])
  })
})
