import type { Schemas } from './api/client'

type Node = Schemas['MenuNodeOut']
type Link = Node & { path: string }

/** 只在服务端授权的叶子中搜索，分组标题也可命中。 */
export function groupMenus(roots: Node[], search = '') {
  const term = search.trim().toLowerCase()
  const groups = roots.find(root => root.key === 'admin')?.children ?? []
  return groups.flatMap(group => {
    const heading = group.children?.length ? group.label : ''
    const links = heading ? group.children ?? [] : [group]
    const items = links.filter((node): node is Link =>
      Boolean(node.path?.startsWith('/admin/') &&
        (heading + ' ' + node.label + ' ' + node.path).toLowerCase().includes(term))
    )
    return items.length ? [{ key: group.key, heading, items }] : []
  })
}
