<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'

const report = useQuery({
  queryKey: ['catalog-bundle-report'],
  queryFn: () => unwrap(api.GET('/api/v1/catalog/bundle-report'))
})
const form = reactive({
  fixed: 0.1, final: 0.01, threshold: -15,
  members: [{ produced: true, cost: 0.04 }, { produced: true, cost: 0.02 }]
})
const pending = ref(false)
const fault = ref('')
const preview = ref<Schemas['EstimateResult']>()
const yuan = (n?:number|null) => n == null ? '待核算' : formatMicros(n)
const micros = (n:number) => Math.round(n*1000000)
watch(form,()=>{ preview.value=undefined; fault.value='' })
async function estimate() {
  pending.value=true
  fault.value=''
  try {
    preview.value = await unwrap(api.POST('/api/v1/catalog/bundle-quote',{ body: {
      fixed_micros: micros(form.fixed), final_micros: micros(form.final),
      threshold_bps: Math.round(100*form.threshold),
      members: form.members.map(m=>({produced:m.produced,cost_micros:micros(m.cost)}))
    }}))
  } catch (e) {
    fault.value=errorText(e)
  } finally {
    pending.value=false
  }
}
</script>

<template>
  <section class="ds-panel bundle">
    <div class="flex items-center justify-between gap-2 flex-wrap">
      <h2>组合分摊与套餐迁移</h2>
      <SButton size="sm" variant="outline" :loading="report.isFetching.value" @click="report.refetch()">刷新分摊</SButton>
    </div>
    <p>最近 100 次组合结算。收入按点点折元或现金实收核算，套餐抵扣的收入留待分摊。缺少渠道成本时保留空值。</p>
    <SAlert v-if="report.error.value" color="destructive" :description="errorText(report.error.value)"/>
    <div v-if="report.data.value">
      <p v-if="report.data.value.losses.length" class="warning">连续两个自然月亏损，请评估下架或调整价格。涉及 {{ report.data.value.losses.join('、') }}</p>
      <details v-for="(r,i) in report.data.value.records" :key="i">
        <summary>{{formatTime(r.at)}} · {{r.model}} {{r.version}} · {{r.mode}} · 毛利 {{yuan(r.margin_micros)}} {{r.warning?' · 需复核':''}}</summary>
        <p>价目 v{{r.price_version}} · 按次价 {{yuan(r.fixed_micros)}} · 降级折算后 {{yuan(r.sale_micros)}} · 告警阈值 {{r.threshold_bps/100}}%</p>
        <div class="totals">
          <span>4001 收入 {{yuan(r.revenue_micros)}}</span>
          <span>5002 成本 {{yuan(r.cost_micros)}}</span>
          <span>4901 差额 {{yuan(r.margin_micros)}}</span>
        </div>
        <p v-for="(s,j) in r.stages" :key="j">{{j===r.stages.length-1?'汇总':'阶段 '+(j+1)}} · {{s.model}} {{s.channel}} · {{s.produced?'已产出':'未产出'}} · {{Object.values(s.usage).reduce((a,b)=>a+b,0)}} Token · {{yuan(s.cost_micros)}}</p>
        <p v-if="r.warning" class="warning">{{r.warning}} <RouterLink v-if="r.proposed_micros" to="/admin/price-books">参考保本价 {{yuan(r.proposed_micros)}}，前往价目复核</RouterLink></p>
      </details>
      <p v-if="!report.data.value.records.length">暂无组合结算。复核上架后，使用客户令牌调用组合别名即可查看明细。</p>
      <details>
        <summary>套餐下架折算清单 · {{report.data.value.transitions.length}} 组</summary>
        <p>下架时按实付金额和剩余时长估算。客户收到站内通知，确认迁移前保留原权益，不自动扣款。</p>
        <p v-if="!report.data.value.transitions.length">暂无受影响的订阅。</p>
        <p v-for="(t,i) in report.data.value.transitions" :key="i">{{t.model}} → {{t.successor}}（{{t.replacement}}）· {{t.count}} 份 · 剩余价值 {{yuan(t.remaining_micros)}} · 预计需补 {{yuan(t.due_micros)}}</p>
      </details>
    </div>
    <details>
      <summary>试算组合降级与毛利</summary>
      <p>按元填写假设的渠道成本，取消勾选可模拟成员未产出。这里只算按次售价与成本差额，不含点点优惠，不发起调用或记账。</p>
      <form @submit.prevent="estimate">
        <fieldset :disabled="pending">
          <div class="totals">
            <label>组合按次价（元）<input v-model.number="form.fixed" type="number" required min="0.000001" max="1000000" step="0.000001"/></label>
            <label>汇总成本（元）<input v-model.number="form.final" type="number" required min="0" max="1000000" step="0.000001"/></label>
            <label>试算告警阈值（%）<input v-model.number="form.threshold" type="number" required min="-100" max="0" step="0.01"/></label>
          </div>
          <div v-for="(m,i) in form.members" :key="i" class="member">
            <label>成员 {{i+1}} 成本（元）<input v-model.number="m.cost" type="number" required min="0" max="1000000" step="0.000001"/></label>
            <label><input type="checkbox" v-model="m.produced" :aria-label="'成员 '+(i+1)+' 已产出'"/>已产出</label>
            <SButton v-if="form.members.length>2" type="button" variant="ghost" size="sm" @click="form.members.splice(i,1)">移除</SButton>
          </div>
          <div class="member">
            <SButton type="button" variant="outline" size="sm" :disabled="form.members.length>=32" @click="form.members.push({produced:true,cost:0})">添加试算成员</SButton>
            <button type="submit" class="estimate">计算分摊</button>
          </div>
        </fieldset>
      </form>
      <SAlert v-if="fault" color="destructive" :description="fault"/>
      <output v-if="preview">
        应收 {{yuan(preview.sale_micros)}} · 分摊 {{yuan(preview.cost_micros)}} · 毛利 {{yuan(preview.margin_micros)}}
        <p v-if="preview.warning" class="warning">{{preview.warning}}<span v-if="preview.proposed_micros">，完整按次保本价参考 {{yuan(preview.proposed_micros)}}</span></p>
      </output>
    </details>
  </section>
</template>

<style scoped>
.bundle{padding:18px;min-width:0;overflow-wrap:anywhere;font-size:14px;font-variant-numeric:tabular-nums}
h2,summary,output{font-weight:600}
h2{font-size:16px}
p{margin:8px 0 12px;line-height:1.6;color:hsl(var(--muted-foreground));font-size:13px}
details{border-top:1px solid hsl(var(--border))}
summary{cursor:pointer;padding:12px 0}
.warning{color:#a65310}
a{text-decoration:underline}
fieldset{min-width:0}
.totals{display:grid;gap:10px;grid-template-columns:repeat(3,minmax(0,1fr));margin:10px 0}
.member{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:12px 0}
input[type=number]{display:block;padding:6px;border-radius:6px;border:1px solid hsl(var(--border));margin-top:5px;width:100%}
input[type=checkbox]{accent-color:hsl(var(--primary));margin-right:6px}
.estimate{border-radius:6px;padding:6px 12px;background:hsl(var(--primary));color:hsl(var(--primary-foreground));cursor:pointer}
@media(max-width:680px){.totals{grid-template-columns:minmax(0,1fr)}}
</style>
