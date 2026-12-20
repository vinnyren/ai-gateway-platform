import { expect, it } from 'vitest'
import { workflows, relatedWorkflows } from './workflows'
import { pageGuides } from './pageGuides'

it('v1.9 每条流程均可从步骤所在的工作台页面发现', () => {
  expect(workflows.map((w) => w.id)).toEqual(
    Array.from({ length: 23 }, (_, i) => 'F' + String(i + 1).padStart(2, '0'))
  )
  for (const flow of workflows) {
    expect(flow.steps).toHaveLength(4)
    expect(flow.note.trim().length).toBeGreaterThan(5)
    for (const [role, page, action, handoff] of flow.steps) {
      expect(role.trim()).not.toBe('')
      expect(handoff.trim()).not.toBe('')
      expect(action.length).toBeGreaterThan(8)
      expect(pageGuides[page], flow.id).toBeDefined()
      expect(relatedWorkflows('/admin/' + page, true), page).toContain(flow)
    }
  }
})
it('未授权角色不可通过共享菜单查阅内部实验流程', () => {
  expect(workflows.filter((w) => w.restricted).map((w) => w.id)).toEqual(['F21', 'F22', 'F23'])
  for (const page of Object.keys(pageGuides)) {
    expect(relatedWorkflows('/admin/' + page, false).every((w) => !w.restricted)).toBe(true)
  }
  expect(relatedWorkflows('/admin/invalid', true)).toEqual([])
})
