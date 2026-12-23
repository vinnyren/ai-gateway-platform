import { describe, it, expect } from 'vitest'
import { checkedConfig, schedule, valid } from './rotation-watch.mjs'

const hour = 3600000
const cutoff = 24 * hour
const at = { at: cutoff, expired: true }
const before = { at: cutoff - 3000 }
function attempts(mark, delay = 100) {
  return [1, 2].flatMap(node => ['旧', '新'].map(key => ({
    node, key, start: mark.at, finish: mark.at + delay,
    status: mark.expired && key === '旧' ? 401 : 200,
    tokens: 4, receipt: node + key,
  })))
}

describe('DEV-05 双入口观察', () => {
  it('使用实际截止时间，短演练和全天窗口分别保留临界检查', () => {
    const marks = schedule(cutoff, cutoff)
    expect(marks.slice(0, 24).map(r => r.at)).toEqual(Array.from({length: 24}, (_, i) => i*hour))
    expect(marks.slice(24).map(r => r.at - cutoff)).toEqual([-20000, -3000, 0, 10000])
    expect(schedule(cutoff, 60000)).toHaveLength(5)
  })
  it('缺任一入口、计量、回执或错过窗口均不能通过', () => {
    const sample = attempts(before)
    expect(valid(before, sample, cutoff)).toBe(true)
    expect(valid(before, [], cutoff)).toBe(false)
    for (const change of [{node:1}, {tokens:0}, {receipt:''}, {status:401}, {finish:cutoff}]) {
      expect(valid(before, [...sample.slice(0,3), {...sample[3], ...change}], cutoff)).toBe(false)
    }
    expect(valid({at:0}, attempts({at:30001}), cutoff)).toBe(false)
  })
  it('以最慢入口收到 401 的时刻为准，替换令牌仍须成功', () => {
    const sample = attempts(at)
    expect(valid(at, attempts(at,5000), cutoff)).toBe(true)
    expect(valid(at, [sample[0],sample[1],attempts(at,5001)[2],sample[3]], cutoff)).toBe(false)
    expect(valid(at, [{...sample[0],status:200}, ...sample], cutoff)).toBe(true)
    for (const status of [200,403,500,0]) {
      expect(valid(at, [{...sample[0],status}, ...sample.slice(1)], cutoff)).toBe(false)
    }
    expect(valid(at, [...sample.slice(0,3), {...sample[3], status:401}], cutoff)).toBe(false)
  })
  it('拒绝外部入口、重复入口、共用演示端口和未知时长', () => {
    const env = {
      TEST_PORTAL:'http://localhost:17110', TEST_FIRST_GATEWAY:'http://127.0.0.1:17111',
      TEST_SECOND_GATEWAY:'http://127.0.0.1:17112', TEST_PROXY_USER:'clock-client',
      TEST_PROXY_ALIAS:'clock-chat', TEST_ROTATION_MODE:'day',
    }
    expect(checkedConfig(env).duration).toBe(cutoff)
    for (const changed of [
      {TEST_FIRST_GATEWAY:env.TEST_SECOND_GATEWAY}, {TEST_ROTATION_MODE:''},
      {TEST_FIRST_GATEWAY:'https://example.org:17111'}, {TEST_PORTAL:'http://localhost:8890'},
    ]) expect(() => checkedConfig({...env, ...changed})).toThrow()
  })
})
