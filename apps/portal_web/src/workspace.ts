import type { Schemas } from './api/client'

type Node = Schemas['MenuNodeOut']
type Link = Node & { path: string }
type Group = { key: string; heading: string; items: Link[] }

// 仅重排已授权的叶子。保留原目录名称和服务端新增的菜单作为搜索入口。
const sections: [string, string[]][] = [
  ['工作台', ['ops.overview', 'ops.approvals', 'ops.runtime']],
  ['模型与网关', ['ops.channels', 'ops.routing', 'ops.gateway', 'ops.keys', 'ops.catalog']],
  ['观测与治理', ['ops.intelligence', 'ops.insights', 'ops.lens', 'ops.lensInsights', 'ops.moderation']],
  ['客户与组织', ['ops.customerManagement', 'ops.customer-orgs', 'ops.kyc', 'ops.compliance', 'ops.downstream']],
  ['计费与结算', ['ops.price-books', 'ops.plans', 'ops.payments', 'ops.refunds', 'ops.redeem', 'ops.statements']],
  ['系统设置', ['ops.integrations', 'ops.sms', 'ops.accounts', 'ops.roles', 'ops.audit']]
]
export function groupMenus(roots: Node[], search = ''): Group[] {
  const term = search.trim().toLowerCase()
  const groups = roots.find(root => root.key === 'admin')?.children ?? []
  const byId = new Map<string, { link: Link; heading: string; group: string }>()
  for (const group of groups) {
    const heading = group.children?.length ? group.label : ''
    for (const node of heading ? group.children ?? [] : [group]) {
      if (node.path && /^\/admin\/[a-z0-9-]+(?:\/[a-z0-9-]+)*$/.test(node.path)) {
        byId.set(node.key, { link: { ...node, path: node.path }, heading, group: group.key })
      }
    }
  }
  const result = new Map<string, Group>()
  function add(id: string, section?: string) {
    const entry = byId.get(id)
    if (!entry) return
    byId.delete(id)
    const { link, heading: source, group } = entry
    const heading = section ?? source
    const key = section ?? group
    if (![heading, source, link.label, link.path].some(x => x.toLowerCase().includes(term))) return
    const current = result.get(key) ?? { key, heading, items: [] }
    current.items.push(link)
    result.set(key, current)
  }
  for (const [heading, ids] of sections) for (const id of ids) add(id, heading)
  for (const id of byId.keys()) add(id)
  return [...result.values()]
}
