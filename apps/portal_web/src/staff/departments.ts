import type { Schemas } from '../api/client'

type Department = Schemas['DepartmentOut']

export interface DepartmentNode {
  dept: Department
  depth: number
}

/**
 * 部门列表 → 按树序平铺（先序遍历，带层级），父部门不在可见范围内的当作根。
 */
export function flattenTree(departments: Department[]): DepartmentNode[] {
  const ids = new Set(departments.map(d => d.id))
  const children = new Map<string | null, Department[]>()
  for (const d of departments) {
    const parent = d.parent_id && ids.has(d.parent_id) ? d.parent_id : null
    children.set(parent, [...(children.get(parent) ?? []), d])
  }
  const out: DepartmentNode[] = []
  const seen = new Set<string>()
  const walk = (parent: string | null, depth: number) => {
    for (const d of (children.get(parent) ?? []).sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'))) {
      if (seen.has(d.id)) continue
      seen.add(d.id)
      out.push({ dept: d, depth })
      walk(d.id, depth + 1)
    }
  }
  walk(null, 0)
  return out
}

/** dept 自身及其全部下级部门的 id */
export function subtreeIds(departments: Department[], rootId: string): Set<string> {
  const out = new Set([rootId])
  let grew = true
  while (grew) {
    grew = false
    for (const d of departments) {
      if (d.parent_id && out.has(d.parent_id) && !out.has(d.id)) {
        out.add(d.id)
        grew = true
      }
    }
  }
  return out
}
