<script setup lang="ts">
import { useRoute } from 'vue-router'
/** 模型广场上架：价目表里有售价的模型才能上架，展示信息在这里维护。 */
import { computed, reactive, ref, watch } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import {usePlans,paths} from './personal/usePlans'
import {available,type Change} from './personal/api'
import ModelCreate from './personal/ModelCreate.vue'
import ModelEditor from './personal/ModelEditor.vue'
import BundleReport from './BundleReport.vue'
import ProductEditor from './ProductEditor.vue'
import { useStaff } from '../../staff/perms'

type Listing = Schemas['ModelListingOut']
type Capability = NonNullable<Schemas['ModelListingIn']['capabilities']>[number]

const CAPABILITIES: Record<Capability, string> = {
  chat: '对话',
  vision: '图像理解',
  tools: '工具调用',
  reasoning: '深度思考',
  json: '结构化输出',
  embedding: '向量',
  image_generation: '图片生成', audio_transcription: '音频转写',
  rerank: '重排',
  audio: '语音'
}

const queryClient = useQueryClient()
const { can } = useStaff()
const listings = useQuery({ queryKey: ['model-listings'], queryFn: () => unwrap(api.GET('/api/v1/model-listings')) })
const desk=useQuery({queryKey:['product-desk'],queryFn:()=>unwrap(api.GET('/api/v1/catalog/products'))})
const route=useRoute()
const selected=ref('')
watch(()=>route.query.model, model=>{selected.value=typeof model==='string'?model:''},{immediate:true})
const {config,manage,busy,error,message,save:savePlan,refresh:refreshPlans,options}=usePlans()
const privateModels=computed(()=>(desk.data.value?.lines??[]).flatMap(line=>{
  const alias=line.model.slice(4)
  const item=config.value?.models[alias]
  if(!line.model.startsWith('exp/') || !item || !config.value) return []
  return [{...line,alias,item,ready:available(config.value,alias),vendor:item.provider}]
}))
const focused=computed(()=>privateModels.value.find(r=>r.model===selected.value))
const opened=computed(()=>focused.value?.alias??'')
async function updatePlan(data:Change,revision:number){
  if(await savePlan(data,revision)) selected.value=''
}
const destination=(alias:string)=>options.value.find(o=>o.alias===alias)?.id
const stage=ref('all')
type Row=Schemas['ProductLine']&{listing:Listing|null}
const rows=computed<Row[]>(()=> (desk.data.value?.lines??[]).filter(line=>!line.model.startsWith("exp/")).map(line=>({...line,listing:listings.data.value?.find(m=>m.model===line.model)??null})))
const current=computed(()=>rows.value.find(r=>r.model===selected.value))
const labels:Record<string,string>={review:'待复核',draft:'草稿',rejected:'已退回',retired:'已下架',live:'已发布'}
function state(row:Row) {
  return labels[row.status] || (row.legacy && !row.listing?.hidden?'存量展示':row.listing?.hidden?'已隐藏':'未上架')
}
const stats=computed(()=>[
  {id:'all',title:'全部商品',count:rows.value.length+privateModels.value.length},
  ...(config.value?[{id:'personal',title:'内部个人套餐',count:privateModels.value.length}]:[]),
  {id:'active',title:'目录在架',count:rows.value.filter(live).length+privateModels.value.filter(r=>r.item.listed).length},
  {id:'review',title:'待复核',count:rows.value.filter(r=>r.status==='review').length},
  {id:'blocked',title:'待补配置',count:rows.value.filter(blocked).length+privateModels.value.filter(r=>!r.item.checked||!r.item.priced).length}
])
const live=(r:Row)=>!!((r.live && r.live.audience!=='preview') || (r.legacy&&!r.listing?.hidden))
const blocked=(r:Row)=>!r.feeds?.length || !!r.feeds?.some(f=>f.status!=='ready') || r.price_in==null || !!r.problems?.length || !!r.live_problems?.length
function updated(line:Schemas['ProductLine']){
  queryClient.setQueryData<Schemas['ProductDesk']>(['product-desk'],d=>d?{...d,lines:d.lines.map(x=>x.model===line.model?line:x)}:d)
  void queryClient.invalidateQueries({queryKey:['marketplace']})
}

const form = reactive({
  display_name: '',
  vendor: '',
  description: '',
  context_tokens: null as number | null,
  capabilities: [] as Capability[],
  hidden: false,
  sort_order: 0 as number | null
})
function prepare(row: Row) {
  const l = row.listing
  Object.assign(form, {
    display_name: l?.display_name ?? row.model,
    vendor: l?.vendor ?? '',
    description: l?.description ?? '',
    context_tokens: l?.context_tokens ?? null,
    capabilities: [...((l?.capabilities ?? ['chat']) as Capability[])],
    hidden: l?.hidden ?? false,
    sort_order: l?.sort_order ?? 0
  })
}
function toggleCap(c: Capability, on: boolean | 'indeterminate') {
  const retrieval = (value: Capability) => ['embedding','rerank','image_generation','audio_transcription'].includes(value)
  if (on !== true) form.capabilities = form.capabilities.filter(x => x !== c)
  else if (retrieval(c)) form.capabilities = [c]
  else form.capabilities = [...form.capabilities.filter(x => !retrieval(x)), c]
}
async function save(row: Row) {
  await unwrap(
    api.PUT('/api/v1/model-listings/{model}', {
      params: { path: { model: row.model } },
      body: {
        display_name: form.display_name.trim(),
        vendor: form.vendor.trim(),
        description: form.description.trim(),
        context_tokens: form.context_tokens || null,
        capabilities: form.capabilities,
        hidden: form.hidden,
        sort_order: form.sort_order ?? 0
      }
    })
  )
  await queryClient.invalidateQueries({ queryKey: ['model-listings'] })
}
const filter=ref('')
const commercial=computed(()=>rows.value.filter(r=>(stage.value==='all'||(stage.value==='active'?live(r):stage.value==='blocked'?blocked(r):r.status===stage.value)) &&
  [r.model,r.listing?.display_name,r.listing?.vendor,r.draft?.listing.display_name,r.live?.listing.display_name].some(x=>x?.toLowerCase().includes(filter.value.trim().toLowerCase()))))
const visible=computed(()=>[
 ...privateModels.value.filter(r=>stage.value==='all'||stage.value==='personal'||(stage.value==='active'&&r.item.listed)||(stage.value==='blocked'&&!r.item.checked||!r.item.priced))
   .filter(r=>[r.model,r.item.title,r.item.model,r.vendor].some(x=>x.toLowerCase().includes(filter.value.trim().toLowerCase()))),
 ...commercial.value
])
const columns=[{accessorKey:'model',header:'模型 / 商品'},{accessorKey:'listing',header:'展示资料'},{accessorKey:'price_in',header:'供给与计价'},{accessorKey:'status',header:'状态与操作'}]
</script>
<template>
<section class="flex flex-col gap-4">
  <header>
    <h1 class="text-xl font-semibold">模型上架</h1>
    <p class="text-sm text-muted-foreground"><span v-if="config">个人套餐上架后仅供授权员工使用。</span>公开商品先配置渠道与价目，再定义商品。保存资料不会发布新商品。复核通过后按组织范围展示，隐藏和下架均不吊销已有令牌。</p>
  </header>
  <SAlert v-if="desk.error.value || listings.error.value" color="destructive" :description="errorText(desk.error.value || listings.error.value)"/>
  <ProductEditor v-if="current && desk.data.value" :key="current.model" :line="current" :material="current.listing??undefined" :desk="desk.data.value" @back="selected=''" @changed="updated"/>
  <template v-else>
    <SDialog :open="!!focused" title="配置上架" @update:open="(v:boolean)=>{if(!v)selected=''}">
      <ModelEditor v-if="config&&opened" :key="opened" :config="config" :alias="opened" :disabled="!manage||!can('catalog:manage')||!config.channels[opened].mine" :busy="busy" @save="updatePlan"/>
      <p v-if="error" role="alert" class="text-destructive">{{error}}</p>
    </SDialog>
    <p v-if="!focused&&(error||message)" role="status">{{error||message}}</p>
    <div v-if="config && manage && can('catalog:manage') && can('channel:manage') && can('channel:manage_experiment')" class="flex flex-wrap items-center gap-3 text-sm">
      <ModelCreate />
      <RouterLink class="text-primary" to="/admin/channels">渠道与试调</RouterLink>
      <RouterLink class="text-primary" to="/admin/price-books">采购成本</RouterLink>
      <RouterLink class="text-primary" to="/admin/routing">路由设置</RouterLink>
    </div>
    <div class="catalog-stats ds-panel">
      <button v-for="s in stats" :key="s.id" :aria-pressed="stage===s.id" @click="stage=s.id">{{s.title}} <strong>{{s.count}}</strong></button>
    </div>
    <div class="ds-panel catalog-list">
      <div class="ds-toolbar catalog-toolbar">
        <SInput v-model="filter" class="w-64 max-w-full" aria-label="筛选模型" placeholder="模型 ID、名称或厂商" clearable />
        <span class="text-sm">当前价目 v{{desk.data.value?.version??'—'}}</span>
        <RouterLink v-if="can('channel:read')" class="text-primary" to="/admin/channels">接入渠道 ↗</RouterLink>
        <RouterLink v-if="can('price_book:read')" class="text-primary" to="/admin/price-books">设置售价 ↗</RouterLink>
        <SButton variant="outline" :loading="desk.isFetching.value" @click="desk.refetch(); listings.refetch(); if(config)refreshPlans()">刷新目录</SButton>
      </div>
      <p v-if="commercial.some(r=>r.legacy)" class="text-sm text-muted-foreground">
        存量展示沿用升级前的目录。编辑资料会直接更新存量展示。选择「配置上架」并完成复核后，后续发布统一走版本审核。
      </p>
      <p v-if="!visible.length && !desk.isFetching.value" class="ds-empty">没有符合条件的商品。接入新渠道或新增价目后，候选模型会显示在这里。</p>
      <STable v-else :columns="columns" :data="visible" :row-key="(r:{model:string})=>r.model" :multiple="false">
        <template #model="{row}"><code>{{row.model}}</code>
          <small v-if="row.item" class="block text-primary">个人套餐 · 仅内部 · 修订 {{row.revision}}</small>
          <small v-else class="block text-muted-foreground">{{(row.draft??row.live)?.kind==='plan'?'套餐':(row.draft??row.live)?.kind==='bundle'?'组合模型':'单模型'}} · 修订 {{row.revision}}</small>
        </template>
        <template #listing="{row}">
          <div v-if="row.item">{{row.item.title}}<small class="block">{{row.vendor}}<template v-if="row.item.model!==row.item.title"> · {{row.item.model}}</template></small></div>
          <div v-else-if="row.live||row.draft">{{(row.draft??row.live)?.listing.display_name}} · {{(row.draft??row.live)?.listing.vendor}}
            <small class="block">{{row.status==='retired'?'历史':row.draft?'待发布':'生效'}} {{row.draft?.version||row.live?.version}} · {{formatTime(row.updated_at)}}</small>
            <small v-if="row.draft && row.live" class="block">线上仍为 {{row.live.version}}</small>
          </div>
          <div v-else-if="row.listing">{{row.listing.display_name}} · {{row.listing.vendor}}
            <small class="block">{{row.listing.capabilities.map((c:string)=>CAPABILITIES[c as Capability]??c).join('、')}} · 排序 {{row.listing.sort_order}}</small>
          </div>
          <span v-else class="text-muted-foreground">未维护</span>
        </template>
        <template #price_in="{row}">
          <div v-if="row.item">¥{{row.item.inputRate/1e6}} / ¥{{row.item.outputRate/1e6}} 每百万 Token
            <small class="block">输入 / 输出成本 · 价目 v{{config?.priceVersion}} · 上限 {{row.item.limit}}</small>
          </div>
          <template v-else><span>{{row.price_in==null?'缺少售价':'已有标准价'}} · {{row.feeds?.length??0}} 渠道</span>
          <small class="block" :class="{'text-warning':blocked(row)}">{{row.problems?.[0]||row.live_problems?.[0]||row.feeds?.find((f:Schemas['Feed'])=>f.status!=='ready')?.reason || (row.feeds?.length?'试跑与回读通过':'待接入渠道')}}</small>
          </template>
        </template>
        <template #status="{row}">
          <div v-if="row.item" class="flex flex-wrap items-center gap-2">
            <STag size="sm" variant="soft" :color="row.ready?'success':'secondary'" :content="row.ready?'已上架':row.item.listed?(!row.item.priced?'缺成本价':'目标未就绪'):'未上架'"/>
            <SButton size="sm" variant="outline" @click="selected=row.model;message=''">{{manage?'配置上架':'查看配置'}}</SButton>
            <RouterLink v-if="can('integration:read')" :to="paths.route(row.alias)" class="text-primary">路由设置</RouterLink>
            <RouterLink v-if="destination(row.alias)&&can('integration:read')" :to="paths.play(destination(row.alias)!)" class="text-primary">Playground</RouterLink>
          </div>
          <div v-else class="flex flex-wrap items-center gap-2">
            <STag size="sm" variant="soft" :color="live(row)?'success':'secondary'" :content="state(row)"/>
            <SButton size="sm" variant="outline" @click="selected=row.model">{{!can('catalog:manage')?'查看配置':row.status==='review'?'查看复核':'配置上架'}}</SButton>
          <ActionDialog
            v-if="can('catalog:manage') && !row.live && !row.draft"
            :label="row.listing ? '编辑资料' : '填写资料'"
            variant="ghost"
            :title="`模型展示信息 · ${row.model}`"
            :field="null"
            confirm-text="保存"
            :ready="form.display_name.trim() !== '' && form.vendor.trim() !== ''"
            :action="() => save(row)"
            @open="prepare(row)"
          >
            <label class="flex flex-col gap-1 text-sm">展示名称<SInput v-model="form.display_name" :maxlength="200" /></label>
            <label class="flex flex-col gap-1 text-sm">厂商<SInput v-model="form.vendor" :maxlength="100" /></label>
            <label class="flex flex-col gap-1 text-sm">简介<STextarea v-model="form.description" :maxlength="2000" :autosize="{ minRows: 2, maxRows: 6 }" /></label>
            <label class="flex flex-col gap-1 text-sm">上下文长度（token）<SInputNumber v-model="form.context_tokens" :min="1" /></label>
            <p class="text-xs text-muted-foreground">向量和重排需单独上架。模型已有启用渠道时，广场优先展示渠道的接口类型与调用上限。</p>
            <div class="flex flex-wrap gap-3 text-sm">
              <SCheckbox
                v-for="(label, c) in CAPABILITIES"
                :key="c"
                :label="label"
                :model-value="form.capabilities.includes(c)"
                @update:model-value="(v: boolean | 'indeterminate') => toggleCap(c, v)"
              />
            </div>
            <label class="flex flex-col gap-1 text-sm">排序（小的在前）<SInputNumber v-model="form.sort_order" /></label>
            <label class="flex items-center gap-2 text-sm"><SSwitch v-model="form.hidden" />隐藏存量展示资料</label>
          </ActionDialog>
        </div>
      </template>
    </STable>
    </div>
    <BundleReport v-if="can('catalog:read') && can('price_book:read')" />
    <p class="text-xs text-muted-foreground">存量展示沿用升级前的公开资料。新商品需要检查配置并提交复核。待补配置包括无授权渠道、未完成试跑或缺少售价的商品。</p>
  </template>
  </section>
</template>

<style scoped>
.catalog-toolbar{justify-content:flex-start;gap:12px 18px;font-size:14px}
.catalog-toolbar span{margin-right:auto;color:hsl(var(--muted-foreground))}
.catalog-toolbar a:hover{text-decoration:underline}
.catalog-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(138px,1fr));overflow:hidden}
.catalog-stats button{display:flex;justify-content:space-between;align-items:center;padding:15px 20px;font-size:14px;cursor:pointer;border-bottom:2px solid transparent;gap:10px}
.catalog-stats button[aria-pressed=true]{color:hsl(var(--primary));background:#f2faf9;border-color:currentColor}
strong{font-size:21px;font-variant-numeric:tabular-nums}
small{font-size:12px;margin-top:5px;max-width:210px;overflow-wrap:anywhere;white-space:normal}
.catalog-toolbar :deep(input[data-vean-input-control]){border:0;padding:0;box-shadow:none}
@media(max-width:740px){
.catalog-list :deep(table),.catalog-list :deep(tbody){display:block;width:100%!important;min-width:0!important}
.catalog-list :deep(thead),.catalog-list :deep(colgroup){display:none}
.catalog-list :deep(tbody tr){display:grid;grid-template-columns:minmax(0,1fr);gap:8px;padding:14px 16px;border-top:1px solid hsl(var(--border))}
.catalog-list :deep(tbody td){width:auto!important;padding:0;white-space:normal;overflow-wrap:anywhere}
.catalog-list :deep(tbody td:first-child){display:flex;justify-content:space-between;gap:12px;font-weight:600}
.catalog-list :deep(tbody td:first-child small){margin-top:0;font-weight:400}
.catalog-list small{max-width:none}
.catalog-toolbar{display:grid;grid-template-columns:auto auto 1fr;gap:10px}
.catalog-toolbar :deep([data-vean-input-root]){grid-column:1/-1;width:100%}
.catalog-toolbar :deep([data-vean-button]:last-child){justify-self:end}
.catalog-toolbar span{grid-column:1/-1}
.catalog-stats{grid-template-columns:repeat(2,minmax(0,1fr))}.catalog-stats button{padding:9px 12px}}
</style>
