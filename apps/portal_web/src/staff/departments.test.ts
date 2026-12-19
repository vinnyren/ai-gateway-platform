import { describe, expect, it } from 'vitest'

import type { Schemas } from '../api/client'
import { flattenTree, subtreeIds } from './departments'

const dept = (id: string, name: string, parent_id: string | null = null): Schemas['DepartmentOut'] => ({
  id,
  name,
  parent_id,
  budget_micros: null,
  budget_period: null,
  budget_suspended: false,
  experiment_access: false,
  litellm_team_id: null,
  retain_content: false,
  content_sample_percent: 100,
  status: 'active'
})

describe('department tree', () => {
  const list = [dept('c', '研发一组', 'b'), dept('b', '研发部'), dept('a', '财务部'), dept('d', '孤儿', 'zz')]
  it('flattens in pre-order with depth; unknown parents become roots', () => {
    const order = flattenTree(list).map(n => n.dept.id)
    expect(order.indexOf('c')).toBe(order.indexOf('b') + 1)
    expect(flattenTree(list).find(n => n.dept.id === 'c')?.depth).toBe(1)
    expect(flattenTree(list).find(n => n.dept.id === 'd')?.depth).toBe(0)
  })
  it('collects a subtree', () => {
    expect([...subtreeIds(list, 'b')].sort()).toEqual(['b', 'c'])
  })
})
