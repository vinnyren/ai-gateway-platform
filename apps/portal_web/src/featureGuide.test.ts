import {expect,it} from 'vitest'
import {topics} from './featureGuide'
import {pageGuides} from './pageGuides'

it('164 项说明均有页面，编号唯一并保留原始优先级',()=>{
  expect(new Set(topics.map(x=>x[0])).size).toBe(164)
  expect(['P0','P1','P2'].map(p=>topics.filter(x=>x[2]===p).length)).toEqual([59,78,27])
  for(const [id,name,,route,,guide] of topics){
    expect(pageGuides[route],id).toBeDefined()
    expect(name).not.toBe('')
    expect(guide.length,id).toBeGreaterThan(12)
  }
})
