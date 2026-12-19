import { describe, expect, it } from 'vitest'
import { groupMenus } from './workspace'

const item = { key: 'control.cost-report', label: '成本分摊', path: '/admin/cost-report', children: [] }
const menu = [{ key: 'admin', label: '管理工作台', path: '/admin', children: [
  { key: 'control', label: '企业内控', path: null, children: [item] },
  { key: 'bad', label: '未知', path: '/ops', children: [] }
] }]
describe('工作台的授权目录', () => {
  it('只搜索已授权菜单，不接纳旧平台根路径', () => {
    expect(groupMenus([])).toEqual([])
    expect(groupMenus(menu, '渠道')).toEqual([])
    expect(groupMenus(menu).map(g => g.items)).toEqual([[item]])
  })
  it('可通过分组、名称或路径查找，没有搜索词时恢复全部', () => {
    for (const q of ['企业', '成本', 'COST', '']) expect(groupMenus(menu, q)[0]?.items).toEqual([item])
  })
})
