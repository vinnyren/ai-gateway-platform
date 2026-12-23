<script setup lang="ts">
import { elapsed, money, reason, steps, when, type Receipt } from './api'
const props = defineProps<{ item: Receipt; manage: boolean; busy: boolean }>()
defineEmits<{ sync: [] }>()
function parts() {
  const { tokens: t, prompt, completion, inputRate: i, outputRate: o, rates: r } = props.item
  if (!t) return []
  return [
    { label: '输入', count: prompt! - t.cache_read_tokens - t.cache_write_tokens, rate: i },
    { label: '缓存读取', count: t.cache_read_tokens, rate: r?.cache_read ?? i },
    { label: '缓存写入', count: t.cache_write_tokens, rate: r?.cache_write ?? i },
    { label: '输出', count: completion! - t.reasoning_tokens, rate: o },
    { label: '推理', count: t.reasoning_tokens, rate: r?.reasoning ?? o }
  ].filter((part) => part.count > 0)
}
</script>
<template>
  <article class="bill" data-testid="live-detail">
    <div class="row between">
      <h2>调用明细</h2>
      <b :class="item.error ? 'bad' : 'good'">{{ reason(item) }}</b>
    </div>
    <p class="hint">
      {{ when(item.start) }}　{{ item.provider }} · {{ item.action === 'test' ? '渠道试调' : 'Playground' }} ·
      {{ item.channel }} · 价目 v{{ item.priceVersion }}
    </p>
    <code>{{ item.route }} → {{ item.model }} · {{ item.verified ? '上游版本匹配' : '版本未确认' }}</code>

    <div class="stats">
      <div>
        总用量<b>{{
          item.tokens ? (item.prompt! + item.completion!).toLocaleString() + ' Token' : '待核对'
        }}</b>
      </div>
      <div>
        首个文本<b>{{ item.first == null ? '—' : item.first + ' ms' }}</b>
      </div>
      <div>
        总耗时<b>{{ elapsed(item) }}</b>
      </div>
      <div>
        估算成本<b>{{ money(item.amount) }}</b>
      </div>
    </div>
    <h3>计费明细</h3>
    <template v-if="item.tokens">
      <div v-for="part in parts()" :key="part.label" class="formula">
        <b>{{ part.label }}</b
        ><span>{{ part.count }} Token × ¥{{ part.rate / 1e6 }} / 百万</span>
        <strong>{{ money((part.count * part.rate) / 1e6) }}</strong>
      </div>
      <div v-if="item.fixed" class="formula">
        <b>按次费用</b><strong>{{ money(item.fixed) }}</strong>
      </div>
      <p class="hint">按本次调用冻结的渠道成本价核算，分项显示至小数后六位，合计一次向上取整到微元。</p>
      <p class="hint" v-if="item.imported">迁移前回执，按当时的参考单价在平台价目中复算。</p>
      <p class="hint" v-else-if="item.action === 'test'">渠道直连试调 · 未经过业务路由</p>
      <p class="hint" v-else-if="item.routeVersion">
        路由版本 {{ item.routeVersion }} · 上架修订 {{ item.release }}
      </p>
    </template>
    <p v-else class="bad">尚无可核算用量，请核对供应商记录。</p>
    <p class="hint">客户扣款 ¥0.00 · 个人套餐按供应商规则抵扣。接口未返回实际账单金额。</p>
    <hr />
    <div class="row between">
      <h3>链路追踪</h3>
      <div v-if="item.link" class="row">
        <RouterLink :to="'/admin/lens?trace=' + item.id">完整链路 ↗</RouterLink>
        <RouterLink :to="'/admin/lens?trace=' + item.link">网关请求 ↗</RouterLink>
      </div>
      <button v-else-if="item.end && manage" :disabled="busy" @click="$emit('sync')">重新同步索引</button>
    </div>
    <p class="hint">
      请求号 {{ item.id }}<br />上游 {{ item.reference || '未返回编号' }} · HTTP {{ item.http || '—' }} ·
      输出上限 {{ item.limit }} · 超时 {{ item.timeout }} 秒
    </p>
    <div v-for="s in item.steps" :key="s.name" class="step-line">
      <span :class="{ bad: s.failed }">{{ steps[s.name] }}</span>
      <div>
        <i
          :style="{
            left: (100 * (s.start - item.start)) / (item.end - item.start) + '%',
            width: (100 * (s.end - s.start)) / (item.end - item.start) + '%'
          }"
        ></i>
      </div>
      <span>{{ elapsed(s) }}</span>
    </div>
    <small>上游推理包含在 OpenCode 会话中。时长按实际起止计算。</small>
  </article>
</template>

<style scoped>
.bill {
  display: grid;
  gap: 12px;
  font-size: 14px;
  overflow-wrap: anywhere;
  min-width: 0;
}
.bill h2,
.bill h3 {
  font-weight: 600;
}
.row,
.formula {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  align-items: center;
}
.between,
.formula {
  justify-content: space-between;
}
.stats {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 9px;
  background: hsl(var(--muted));
  padding: 12px;
  border-radius: 8px;
}
.stats b {
  display: block;
}
.hint,
small {
  font-size: 13px;
  color: hsl(var(--muted-foreground));
}
.good,
a {
  color: hsl(var(--primary));
  font-weight: 600;
}
.bad {
  color: hsl(var(--destructive));
}
.step-line {
  display: grid;
  align-items: center;
  grid-template-columns: 106px minmax(0, 1fr) 82px;
  font-size: 13px;
  gap: 6px;
}
.step-line div {
  height: 7px;
  position: relative;
  background: hsl(var(--muted));
}
.step-line i {
  position: absolute;
  min-width: 2px;
  background: hsl(var(--primary));
  height: 7px;
  border-radius: 5px;
}
.step-line span:last-child {
  text-align: right;
}
</style>
