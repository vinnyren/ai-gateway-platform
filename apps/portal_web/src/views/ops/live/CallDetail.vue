<script setup lang="ts">
import { channels, elapsed, money, reason, steps, when, type Receipt } from './api'
defineProps<{ item: Receipt; reply: string; busy: boolean }>()
defineEmits<{ sync: [] }>()
</script>
<template>
  <article class="work-panel pad" data-testid="live-detail">
    <div class="row between">
      <h2>调用明细</h2>
      <b :class="item.error ? 'bad' : 'good'">{{ reason(item) }}</b>
    </div>
    <p class="hint">
      {{ when(item.start) }}　{{ channels[item.provider] }} ·
      {{ item.action === 'test' ? '渠道试调' : 'Playground' }} · 配置 v{{ item.revision }}
    </p>
    <code>{{ item.route }} → {{ item.model }} · {{ item.verified ? '上游版本匹配' : '版本未确认' }}</code>
    <pre v-if="reply">{{ reply }}</pre>
    <p v-else-if="item.end && !item.error" class="hint">历史记录不保留问题与回答正文。</p>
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
      <div class="formula">
        <b>输入</b><span>{{ item.prompt }} Token × ¥{{ item.inputRate / 1e6 }} / 百万</span
        ><strong>{{ money((item.prompt! * item.inputRate) / 1e6) }}</strong>
      </div>
      <div class="formula">
        <b>输出</b><span>{{ item.completion }} Token × ¥{{ item.outputRate / 1e6 }} / 百万</span
        ><strong>{{ money((item.completion! * item.outputRate) / 1e6) }}</strong>
      </div>
      <p class="hint">
        输入已含缓存读取 {{ item.tokens.cache_read_tokens }}、写入
        {{ item.tokens.cache_write_tokens }}，输出已含推理
        {{ item.tokens.reasoning_tokens }}。分项显示至小数后六位，合计一次向上取整至微元。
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
      <button v-else-if="item.end" :disabled="busy" @click="$emit('sync')">重新同步索引</button>
    </div>
    <p class="hint">
      调用号 live-{{ item.id }}<br />上游 {{ item.reference || '未返回编号' }} · HTTP {{ item.http || '—' }} ·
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
