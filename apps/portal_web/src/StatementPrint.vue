<script setup lang="ts">
import { ref } from 'vue'
import type { Schemas } from './api/client'
import { formatMicros, statusLabel } from './format'
import { site } from './site'

defineProps<{ bill: Schemas['StatementOut'] }>()
const open = ref(false)
const print = () => window.print()
</script>

<template>
  <SButton size="sm" variant="ghost" @click="open = true">打印账单</SButton>
  <SDialog :open="open" title="月结账单摘要" @update:open="(v: boolean) => (open = v)">
    <article class="statement-print">
      <h2>{{ site.brand.name }} · {{ bill.period }} 月结账单</h2>
      <dl>
        <dt>账单编号</dt>
        <dd>{{ bill.id }}</dd>
        <dt>组织编号</dt>
        <dd>{{ bill.customer_org_id }}</dd>
        <dt>出账日</dt>
        <dd>{{ bill.issue_date }}</dd>
        <dt>付款期限</dt>
        <dd>{{ bill.due_date }}</dd>
        <dt v-if="bill.waived_until">宽限至</dt>
        <dd v-if="bill.waived_until">{{ bill.waived_until }}</dd>
        <dt>本期合计</dt>
        <dd>{{ formatMicros(bill.total_micros) }}</dd>
        <dt>应付</dt>
        <dd>{{ formatMicros(bill.amount_due_micros) }}</dd>
        <dt>已核销</dt>
        <dd>{{ formatMicros(bill.paid_micros) }}</dd>
        <dt>状态</dt>
        <dd>{{ statusLabel(bill.status) }}</dd>
      </dl>
      <p>本摘要仅用于对账。分模型明细与核销记录请查看 Excel 文件。</p>
    </article>
    <div class="flex justify-end gap-2 mt-4">
      <SButton variant="ghost" @click="open = false">关闭预览</SButton>
      <SButton @click="print">打印或存为 PDF</SButton>
    </div>
  </SDialog>
</template>
<style>
.statement-print {
  font-size: 14px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}
.statement-print h2 {
  font-size: 18px;
  font-weight: 600;
}
.statement-print dl {
  display: grid;
  grid-template-columns: 6em minmax(0, 1fr);
  gap: 10px;
  padding: 18px 0;
}
.statement-print dd {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.statement-print p {
  font-size: 13px;
  color: hsl(var(--muted-foreground));
}
@media print {
  body:has(.statement-print) *:not(:has(.statement-print), .statement-print, .statement-print *) {
    display: none !important;
  }
  body:has(.statement-print),
  body *:has(.statement-print) {
    display: block !important;
    position: static !important;
    transform: none !important;
    max-width: none !important;
    max-height: none !important;
    width: auto !important;
    height: auto !important;
    overflow: visible !important;
    border: 0 !important;
    box-shadow: none !important;
    background: white !important;
    opacity: 1 !important;
  }
  .statement-print {
    padding: 18mm 10mm;
    color: black;
  }
}
</style>
