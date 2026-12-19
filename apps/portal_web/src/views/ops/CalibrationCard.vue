<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import { useStaff } from '../../staff/perms'
import { parseJsonObject } from '../../staff/json'

const props = defineProps<{ version: number }>()
const { can } = useStaff()
const show = ref(false)
const text = ref('')
const error = ref('')
const pending = ref(false)
const report = ref<Schemas['Report'] | null>(null)
watch(text, () => {
  report.value = null
  error.value = ''
})
const url = '/api/v1/price-books/{version}/calibration'
const params = computed(() => ({ path: { version: String(props.version) } }))
const check = useQuery({
  queryKey: ['calibration', computed(() => props.version)],
  queryFn: () => unwrap(api.GET(url, { params: params.value }))
})
const last = computed(() => check.data.value)
const overdue = computed(
  () => !last.value || Date.now() >= Date.parse(last.value.as_of + 'T00:00:00+08:00') + 14 * 86400000
)
const parsed = computed(() => parseJsonObject(text.value))
const hint =
  '{"source":"厂商价目表","as_of":"YYYY-MM-DD","models":{"模型 ID":{"currency":"CNY","input":2000000,"output":8000000}},"channels":{}}'

async function compare() {
  if (!parsed.value || pending.value) return
  error.value = ''
  report.value = null
  pending.value = true
  try {
    report.value = await unwrap(
      api.POST(url, {
        params: params.value,
        body: parsed.value as Schemas['Snapshot']
      })
    )
    await check.refetch()
  } catch (e) {
    error.value = errorText(e)
  } finally {
    pending.value = false
  }
}

function download() {
  if (!report.value) return
  const link = document.createElement('a')
  const data = new Blob([JSON.stringify(report.value, null, 2)], { type: 'application/json' })
  link.href = URL.createObjectURL(data)
  link.download = 'calibration-v' + props.version + '.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}
</script>

<template>
  <SCard title="双周校准" description="按厂商公开价核对模型基准成本和渠道成本。不会自动改价。">
    <SSpinner v-if="check.isPending.value" />
    <SAlert v-else-if="check.isError.value" color="destructive" :description="errorText(check.error.value)" />
    <div v-else class="flex flex-wrap items-center gap-3 text-sm">
      <STag v-if="overdue" color="warning" variant="soft" content="待校准" />
      <span v-if="last"
        >上次核对 {{ formatTime(last.checked_at) }} · 报价日期 {{ last.as_of }} · 已比 {{ last.compared }} · 变化
        {{ last.changed }} · 缺失 {{ last.missing }} · 新增 {{ last.new }}</span
      >
      <span v-else>当前版本暂无校准记录</span>
      <SButton
        v-if="can('price_book:request')"
        size="sm"
        variant="outline"
        :aria-expanded="show"
        @click="show = !show"
        >{{ show ? '收起校准' : '导入厂商报价' }}</SButton
      >
    </div>
    <form v-if="show && can('price_book:request')" class="mt-4 grid gap-3" @submit.prevent="compare">
      <p class="text-sm text-muted-foreground">
        粘贴公开报价 JSON，不要填入密钥。按每百万 token 的单价乘以 100 万填写，例如人民币 2 元填 2000000。缺失条目会列入报告。
      </p>
      <STextarea
        v-model="text"
        aria-label="厂商报价 JSON"
        :placeholder="hint"
        :disabled="pending"
        :maxlength="500000"
        :autosize="{ minRows: 4, maxRows: 12 }"
      />
      <SAlert v-if="error" color="destructive" :description="error" />
      <div class="flex gap-3">
        <SButton type="submit" :disabled="!parsed" :loading="pending">生成差异报告</SButton>
        <SButton v-if="report" type="button" variant="outline" @click="download">下载报告</SButton>
      </div>
      <div v-if="report" class="text-sm grid gap-2">
        <strong>v{{ report.version }} · {{ report.source }} · {{ report.as_of }}</strong>
        <p v-if="!report.differences.length">所有报价一致</p>
        <details v-for="d in report.differences" :key="d.kind + '/' + d.name">
          <summary class="cursor-pointer">
            {{ d.kind === 'models' ? '模型' : '渠道' }} · {{ d.name }} · {{ d.changed.join('、') }}
          </summary>
          <pre class="overflow-auto">{{
            JSON.stringify({ 当前规则: d.current, 厂商报价: d.published }, null, 2)
          }}</pre>
        </details>
      </div>
    </form>
  </SCard>
</template>
