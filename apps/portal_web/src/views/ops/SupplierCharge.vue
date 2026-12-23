<script setup lang="ts">
import { computed, ref } from 'vue'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { useStaff } from '../../staff/perms'
import { formatMicros } from '../../format'

const props = defineProps<{ day:string; row:Schemas['ClosingRow']; closed:boolean }>()
const emit = defineEmits<{ changed:[] }>()
const { can } = useStaff()
const line = ref('')
const amount = ref('')
const failed = ref('')
const busy = ref(false)
const micros = computed(() => {
  if (!/^\d{1,10}(\.\d{1,6})?$/.test(amount.value)) return null
  const [yuan, fraction = ''] = amount.value.split('.')
  const value = Number(yuan + fraction.padEnd(6, '0'))
  return Number.isSafeInteger(value) ? value : null
})
async function submit() {
  if (busy.value || micros.value === null) return
  const { reference, channel, revision } = props.row
  busy.value = true
  failed.value = ''
  try {
    await unwrap(api.POST('/api/v1/daily-closing/supplier', {
      body: { day:props.day, reference, channel, revision, line:line.value, micros:micros.value }
    }))
    emit('changed')
  } catch (e) { failed.value = errorText(e) }
  finally { busy.value = false }
}
</script>
<template>
  <div v-if="row.channel" class="charge">
    <div>{{ row.channel }} · 采购 {{ row.cost == null ? '未知' : formatMicros(row.cost) }}</div>
    <div v-if="row.supplier_cost != null">
      上游 {{ formatMicros(row.supplier_cost) }} · {{ row.supplier_line }} · 第 {{ row.revision }} 版
      <strong v-if="row.cost !== null && row.supplier_cost !== row.cost">
        相差 {{ Math.abs(row.supplier_cost - row.cost) }} 微元
      </strong>
    </div>
    <div v-else>尚未取得上游凭证</div>
    <details v-if="closed && can(row.revision ? 'ledger:adjust_approve' : 'ledger:adjust_request')">
      <summary>{{ row.revision ? '登记更正单' : '核对上游费用' }}</summary>
      <form @submit.prevent="submit">
        <p v-if="row.revision">需由另一位复核人核实新凭证，原记录保留。</p>
        <label>上游账单行号<input required v-model.trim="line" pattern="[A-Za-z0-9][A-Za-z0-9._:\/\-]{0,95}"
          title="以字母或数字开头，支持点、下划线、冒号、斜杠及短横线" maxlength="96" /></label>
        <label>上游金额（元）<input required v-model.trim="amount" inputmode="decimal" maxlength="17" /></label>
        <p v-if="amount && micros === null" role="alert">请输入非负金额，最多六位小数。</p>
        <p>提交后立即复核当日账目。若有差异，将挂起该客户出账并登记工单。不会扣款。</p>
        <p v-if="failed" role="alert">{{ failed }}</p>
        <SButton type="submit" :disabled="!line || micros === null" :loading="busy">确认登记并复核</SButton>
      </form>
    </details>
  </div>
  <span v-else>缺少关联渠道</span>
</template>
<style scoped>
.charge { min-width:200px; max-width:min(300px,70vw); white-space:normal; overflow-wrap:anywhere }
summary { cursor:pointer; color:hsl(var(--primary)); padding:8px 0 }
form,label { display:grid; gap:6px }
input { width:100%; padding:6px; border:1px solid var(--border); border-radius:6px }
strong,[role=alert] { display:block; color:#b42318 }
</style>
