<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { api, unwrap, errorText, type Schemas } from '../../api/client'
import { session } from '../../auth'
import { formatTime } from '../../format'
import { useStaff } from '../../staff/perms'
import ActionDialog from '../../staff/ActionDialog.vue'
import '../AlertControls.css'

type Sample=Schemas['ReviewCase']
type Score=Schemas['Rating']
const props=defineProps<{model:string}>()
const emit=defineEmits<{updated:[]}>()
const {can}=useStaff()
const manage=computed(()=>can('integration:manage'))
const client=useQueryClient()
const expanded=ref(false)
const query=useQuery({queryKey:['lens-quality'],enabled:expanded,
  queryFn:()=>unwrap(api.GET('/api/v1/lens/intelligence/quality'))})
const data=query.data
const choices=(sample:Sample)=>data.value?.channels.filter(c=>c.model===sample.model)??[]
const included=(value:string)=>value.includes(props.model.trim())
const samples=computed(()=>data.value?.cases.filter(c=>included(c.model))??[])
const scores=computed(()=>data.value?.channels.filter(c=>included(c.model)&&c.samples>0)??[])
const reports=computed(()=>data.value?.changes.filter(c=>included(c.evidence.model))??[])
const changeLabel:Record<string,string>={
  'routing.simulate':'待送审','routing.submit':'等待独立复核','routing.approve':'已批准，请核对路由回读',
  'routing.reject':'已驳回','routing.withdraw':'已撤回', stale:'路由版本已更新，请重新仿真'
}
const channel=ref('')
const human=ref<number|string>('')
const message=ref('')
const valid=computed(()=>channel.value && Number.isInteger(human.value) && +human.value>=0 && +human.value<=100)
const format=(n:number|null)=>n===null?'无有效样本':Number(n.toFixed(2))+' 分'
async function label(sample:Sample,reason:string){
  await unwrap(api.POST('/api/v1/lens/intelligence/quality',{body:{
    evaluation:sample.evaluation,item:sample.item,channel_id:channel.value,score:Number(human.value),reason
  }}))
  await query.refetch()
  message.value='已记录人工复核，并重新汇总渠道评分。'
  emit('updated')
}
async function simulate(row:Score,reason:string) {
  const id=await unwrap(api.POST('/api/v1/lens/intelligence/ratings',{body:{
    channel_id:row.channel_id,revision:row.revision,quality:row.quality!,reason
  }}))
  await query.refetch()
  message.value='已生成路由仿真 #'+id+'，请核对影响再送审。'
}
async function submit(simulation_id:number) {
  await unwrap(api.POST('/api/v1/lens/intelligence/ratings/{simulation_id}/submit',{params:{path:{simulation_id}}}))
  await Promise.all([query.refetch(),client.invalidateQueries({queryKey:['routing']})])
  message.value='已送交路由审批，等待另一位管理员复核。'
}
</script>

<template>
  <details class="alert-controls rounded-lg border bg-card" @toggle="expanded=($event.target as HTMLDetailsElement).open">
    <summary>质量抽检与渠道评分</summary>
    <div v-if="expanded" class="content">
      <div class="bar">
        <p>先在 Lens 开发者的「提示词与评测」运行配对评测，再核对候选样例与实际渠道。离线结果由提交人提供，不能证明厂商表现。</p>
        <SButton variant="outline" size="sm" @click="query.refetch()">刷新抽检</SButton>
      </div>
      <SAlert v-if="query.error.value" color="destructive" :description="errorText(query.error.value)" />
      <SSpinner v-if="query.isPending.value" />
      <p v-if="message" role="status">{{message}}</p>
      <template v-if="data">
        <strong>候选样例 · {{samples.length}} 条</strong>
        <p>按答案去除首尾空白后的精确匹配自动打分，命中为 100 分，未命中为 0 分。只保留命中结果，标注时请对照已授权的原始评测材料。</p>
        <p v-if="data.more">仅展示最近 100 次评测的前 500 条样例。</p>
        <p v-if="!samples.length">当前模型筛选下暂无评测。</p>
        <div class="max-h-80 overflow-y-auto">
          <article v-for="item in samples" :key="item.evaluation+'-'+item.item">
            <div class="min-w-0">
              <b>{{item.model}} · 评测 #{{item.evaluation}} · {{item.dataset}} / 样例 #{{item.item}}</b>
              <p>{{item.mode==='offline'?'离线':'网关'}} · 自动 {{item.automated}} 分 · {{item.channel?item.channel+' · 人工 '+item.score+' 分':'待复核'}}</p>
              <p v-if="item.reason">{{item.actor}} · {{item.reason}}</p>
              <details><summary>查看合成样例</summary><p>输入 {{item.sample}}</p><p>预期 {{item.expected}}</p></details>
              <RouterLink v-if="item.trace_id" :to="{path:'/admin/lens',query:{trace:item.trace_id}}">查看关联证据</RouterLink>
            </div>
            <template v-if="manage && !item.channel">
              <span v-if="!choices(item).length">无匹配的正式渠道</span>
              <ActionDialog v-else label="标注质量" :ready="!!valid" @open="channel=''; human=''"
               :action="(reason:string)=>label(item,reason)" description="确认样例来源后选择实际候选渠道，每个样例只能标注一次。请勿填写用户正文和密钥。">
                <div class="alert-fields">
                  <label>实际渠道<select class="rounded border p-2" v-model="channel" required>
                    <option value="">请选择</option><option v-for="c in choices(item)" :value="c.channel_id" :key="c.channel_id">{{c.channel}}</option>
                  </select></label>
                  <label>人工评分（0 至 100）<input type="number" min="0" max="100" step="1" required v-model.number="human"/></label>
                </div>
              </ActionDialog>
            </template>
          </article>
        </div>
        <strong>近七日渠道评分</strong>
        <p>对已标注样例分别求自动分和人工分的均值，再与有效的正式验真分等权平均并取整。提交仿真仅替换该渠道的质量分，保留原策略与重试参数。</p>
        <p v-if="!scores.length">暂无已标注样例</p>
        <article v-for="c in scores" :key="c.channel_id">
          <div>
            <b>{{c.channel}} · {{c.model}} · 综合 {{format(c.quality)}}</b>
            <p>{{c.samples}} 个样例 · 自动 {{format(c.automated)}} · 人工 {{format(c.human)}} · 验真 {{format(c.verification)}}</p>
          </div>
          <ActionDialog v-if="manage && can('integration:read') && c.ready" label="仿真质量分" :action="(t:string)=>simulate(c,t)"
            description="读取当前路由版号和网关配置，推演近 30 日调用的影响。仿真不会修改线上配置。" />
          <small v-else-if="!c.ready">请先核查渠道投影</small>
        </article>
        <div class="bar"><strong>评分仿真与审批</strong><RouterLink v-if="can('integration:read')" to="/admin/routing">路由审批与回读 →</RouterLink></div>
        <p v-if="!reports.length">暂无评分仿真</p>
        <article v-for="r in reports" :key="r.simulation_id">
          <div>
            <b>#{{r.simulation_id}} · {{r.evidence.channel}} · {{format(r.evidence.quality)}} · {{changeLabel[r.status]}}</b>
            <p>{{formatTime(r.created_at)}} · 基于路由 V{{r.previous}} · 影响 {{r.affected}} 次调用</p>
            <p>{{r.strategy==='cost-based-routing'?'当前成本路由会使用此质量分':'当前策略不使用质量分，批准后仅保存评分配置'}}</p>
          </div>
          <ActionDialog v-if="r.status==='routing.simulate'&&manage&&r.actor===session.user?.profile.sub"
            label="评分送审" :field="null" :action="()=>submit(r.simulation_id)" description="送交路由审批，须由其他管理员核对影响后批准。" />
        </article>
      </template>
    </div>
  </details>
</template>
