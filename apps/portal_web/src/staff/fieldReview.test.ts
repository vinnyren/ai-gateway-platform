import {expect,it} from 'vitest'
import { reviewFields } from './fieldReview'

it('逐条显示审批内容，零价、关闭、未设置和空列表可区分',()=>{
  const rows=reviewFields({rules:[{input:0,enabled:false,output:null,channels:[]}],opaque:'<text>'})
  expect(rows.map(r=>r.text)).toEqual(['0','否','未设置','无条目','<text>'])
  expect(rows[0]?.path).toBe('规则 / 第 1 项 / 输入')
  expect(rows[4]?.path).toBe('opaque')
})
