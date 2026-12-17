import type { Schemas } from '../api/client'

type CatalogMenu = Schemas['CatalogMenuOut']
type Point = Schemas['PointOut']

export interface PointGroup {
  key: string
  /** 「运营后台 / 财务 / 退款」 */
  label: string
  points: Point[]
}

/** 功能点目录 → 按叶子菜单分组的平铺列表，供角色编辑勾选。 */
export function flattenCatalog(menus: CatalogMenu[], trail: string[] = []): PointGroup[] {
  const out: PointGroup[] = []
  for (const m of menus) {
    const path = [...trail, m.label]
    if (m.points.length) out.push({ key: m.key, label: path.join(' / '), points: m.points })
    if (m.children?.length) out.push(...flattenCatalog(m.children, path))
  }
  return out
}
