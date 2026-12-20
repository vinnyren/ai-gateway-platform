<script setup lang="ts">
import {computed,ref} from 'vue'
import {useQuery,useQueryClient} from '@tanstack/vue-query'
import {api,errorText,unwrap,type Schemas} from '../../api/client'
import {formatTime} from '../../format'

type Input=Schemas['LabInput']
const open=ref(false)
const quota=ref<2|5|10>(5)
const fixture=ref<'sample_a'|'sample_b'>('sample_a')
const pending=ref(false)
const fault=ref('')
const cache=useQueryClient()
const status=useQuery({
  queryKey:['offline-lab'],
  queryFn:()=>unwrap(api.GET('/api/v1/operations/offline-lab')),
  enabled:open,
  retry:false,
  refetchOnWindowFocus:false
})
const board=computed(()=>status.data.value)
const state=computed(()=>board.value?.state)
const lifecycle={empty:'待创建',active:'实验中',invalid:'标识失效',quarantined:'已隔离',retired:'已退役'}
const canCreate=computed(()=>state.value?.status==='empty'||state.value?.status==='retired')
const running=computed(()=>state.value?.status==='active')
async function step(action:Input['action']) {
  if(!board.value||pending.value) return
  const body:Input={action,revision:board.value.revision,allowance:quota.value,fixture:fixture.value}
  pending.value=true
  fault.value=''
  try {
    const next=await unwrap(api.POST('/api/v1/operations/offline-lab',{body}))
    cache.setQueryData(['offline-lab'],next)
  } catch(e) {
    fault.value=errorText(e)
    await status.refetch()
  } finally {pending.value=false}
}
function report() {
  if(!board.value||!state.value) return
  const lines=[
    '枢衡 · 本地合成实验记录',
    '仅说明虚拟样本状态，不涉及真实账号、网络或账务。',
    state.value.marker+' · '+lifecycle[state.value.status],
    '可用次数 '+(state.value.status==='retired'?0:state.value.quota-state.value.spent),
    ...board.value.checks.map(c=>c.label+' · '+(c.ok?'通过':'未通过')),
    ...board.value.history.map(h=>[formatTime(h.at),h.marker,h.passed?'处理':'拒绝',h.message].join(' · '))
  ]
  const url=URL.createObjectURL(new Blob([lines.join('\n')],{type:'text/plain;charset=utf-8'}))
  const link=document.createElement('a')
  link.href=url
  link.download='offline-lab-'+board.value.revision+'.txt'
  link.click()
  setTimeout(()=>URL.revokeObjectURL(url),1000)
}
</script>
<template>
  <details class="ds-panel p-4 lab" @toggle="open=($event.target as HTMLDetailsElement).open">
    <summary class="font-semibold cursor-pointer">本地合成实验 · 订阅与出口隔离</summary>
    <p>仅授权实验人员可见。使用两个固定虚拟节点和平台生成的无效标识。不会发起外部请求、接收凭据、切换账号或修改真实渠道。实验状态由授权人员共享。</p>
    <SAlert v-if="fault || status.isError.value" color="destructive" :description="fault || errorText(status.error.value)" />
    <div class="bar">
      <SButton size="sm" variant="outline" :loading="status.isFetching.value" :disabled="pending" @click="status.refetch()">重读实验状态</SButton>
      <SButton v-if="board?.history.length" size="sm" variant="ghost" @click="report">下载合成记录</SButton>
    </div>
    <section v-if="state && board" aria-label="合成实验状态">
      <div class="bar">
        <strong>{{ state.marker }} · {{ lifecycle[state.status] }}</strong>
        <span>第 {{state.round_no}} 轮</span>
        <span>模拟余量 {{ state.status==='retired'?0:state.quota-state.spent }} / {{state.quota}}</span>
        <span>累计执行 {{state.accepted}} 次 · 拒绝 {{state.refused}} 次</span>
        <span v-if="state.paused && running">冷却中</span>
        <span v-if="state.status==='retired'">废止余量 {{state.affected}} 次</span>
      </div>
      <p v-if="board.history[0]" role="status">{{board.history[0].message}}</p>
      <fieldset :disabled="pending" class="bar">
        <template v-if="canCreate">
          <label>每轮模拟配额
            <select v-model.number="quota"><option v-for="n in [2,5,10]" :key="n" :value="n">{{n}} 次</option></select>
          </label>
          <SButton size="sm" @click="step('new')">创建合成样本</SButton>
        </template>
        <template v-else>
          <SButton v-if="running" size="sm" @click="step('verify')">执行六项核验</SButton>
          <SButton size="sm" variant="outline" @click="step('run')">尝试执行一次</SButton>
          <SButton v-if="running && state.paused" size="sm" variant="outline" @click="step('advance')">推进虚拟轮次</SButton>
          <SButton size="sm" variant="outline" @click="step('retire')">退役合成样本</SButton>
        </template>
      </fieldset>
      <p>创建后先核验，再执行一次。每次成功消耗 1 次模拟配额，耗尽后手动推进虚拟轮次。退役会废止余量，保留记录。拒绝不会消耗配额。</p>
      <div v-if="state.status !== 'empty'" class="checks">
        <div v-for="c in board.checks" :key="c.label">
          <strong>{{c.label}} · {{c.ok?'通过':'未通过'}}</strong>
          <p>{{c.detail}}</p>
        </div>
      </div>
      <fieldset v-if="running" :disabled="pending" class="bar">
        <legend class="font-medium">故障与拒绝演练</legend>
        <label>虚拟节点
          <select v-model="fixture"><option value="sample_a">节点甲</option><option value="sample_b">节点乙</option></select>
        </label>
        <SButton size="sm" variant="outline" @click="step('fault')">模拟节点故障</SButton>
        <SButton size="sm" variant="outline" @click="step('recover')">恢复虚拟节点</SButton>
        <SButton size="sm" variant="outline" @click="step('drift')">模拟版本不一致</SButton>
        <SButton size="sm" variant="outline" @click="step('invalidate')">模拟标识失效</SButton>
        <SButton size="sm" variant="outline" @click="step('reject')">模拟拒绝并隔离</SButton>
      </fieldset>
      <p v-if="running">故障后须恢复并重新核验。版本不一致会在核验时触发隔离，标识失效和拒绝事件立即停止执行，只能退役后新建样本。</p>
      <details v-if="board.history.length">
        <summary class="cursor-pointer">查看最近 30 条实验记录</summary>
        <ol class="max-h-64 overflow-auto">
          <li v-for="row in board.history" :key="row.revision">
            {{formatTime(row.at)}} · {{row.marker}} · {{row.passed?'处理':'拒绝'}} · {{row.message}}
          </li>
        </ol>
      </details>
    </section>
  </details>
</template>
<style scoped>
.lab{font-size:14px;overflow-wrap:anywhere}
p{margin:.6rem 0;color:hsl(var(--muted-foreground))}
p[role=status]{color:inherit;font-weight:500}
.bar{display:flex;gap:.65rem;flex-wrap:wrap;align-items:center;margin:.8rem 0;min-width:0}
select{background:hsl(var(--background));border:1px solid hsl(var(--border));border-radius:6px;padding:.4rem}
.checks{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr));gap:1rem}
.checks>div,li{border-bottom:1px solid hsl(var(--border));padding:.65rem 0}
legend{padding:.7rem 0}
</style>
