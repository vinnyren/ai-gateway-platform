<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api, unwrap, errorText } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatUnitPrice } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'
type Spec=Schemas['ProductSpec']
type Line=Schemas['ProductLine']
type Op=Schemas['ProductChange']['action']
type Capability=NonNullable<Spec['listing']['capabilities']>[number]
const props = defineProps<{line:Line,desk:Schemas['ProductDesk'],material?:Schemas['ModelListingOut']}>()
const emit=defineEmits<{changed:[line:Line],back:[]}>()
const { can, me }=useStaff()
const caps:Record<Capability,string>={chat:'对话',vision:'图像理解',tools:'工具调用',reasoning:'深度思考',json:'结构化输出',embedding:'向量',audio:'语音',rerank:'重排',image_generation:'图片生成',audio_transcription:'音频转写'}
const kinds = {single:'单模型',bundle:'组合模型',plan:'订阅套餐'}
const modeLabels:Record<string,string>={chat:'对话',embedding:'向量',rerank:'重排',image_generation:'图片生成',audio_transcription:'音频转写'}
const clone=(x:Spec):Spec=>({...x,inputs:[...(x.inputs??[])],outputs:[...(x.outputs??[])],members:[...(x.members??[])],languages:[...(x.languages??[])],fallback:[...(x.fallback??[])],
  listing:{...x.listing,capabilities:[...(x.listing.capabilities??[])]}})
function initial():Spec {
  const {draft,live,feeds,model}=props.line
  if (draft || live) return clone((draft||live)!)
  const m=props.material
  const mode=feeds?.[0]?.mode ?? 'chat'
  const inputs:Spec['inputs']=mode==='audio_transcription'?['audio']:['text']
  if(mode==='rerank')inputs.push('documents')
  if(m?.capabilities?.includes('vision'))inputs.push('image')
  if(m?.capabilities?.includes('audio'))inputs.push('audio')
  return {kind:'single', inputs,outputs:[mode==='image_generation'?'image':mode==='rerank'?'scores':mode==='embedding'?'vector':'text'], members:[], combination:'router',threshold_bps:-1500,languages:['zh'], plan_code:'',fallback:['block'],
    listing:{display_name:m?.display_name ?? model, vendor:m?.vendor??'', description:m?.description??'',
      sort_order:m?.sort_order??0,hidden:false,context_tokens:m?.context_tokens??feeds?.[0]?.limits??null,
      capabilities:(m?.capabilities?.length?m.capabilities:[mode]) as Capability[]},
    rollout:100,audience:'public',announcement:'',release_notes:'',version:feeds?.[0]?.version??'',
    price_version:props.desk.version,contract_ref:'',documentation:'',successor:'',migration:'',max_output:null}
}
const form=ref<Spec>(initial())
const review=computed(()=>props.line.status==='review')
const manage=computed(()=>can('catalog:manage'))
const own=computed(()=>me.data.value?.subject===props.line.author)
const busy=ref(false)
const fault=ref('')
const info=ref('')
const checked=ref<string[]|null>(props.line.problems?.length?props.line.problems:null)
watch(form,()=>{checked.value=null; fault.value='';info.value=''}, {deep:true})
const plan=computed(()=>props.desk.plans.find(p=>p.code===form.value.plan_code))
const allFeeds=computed(()=>props.desk.lines.filter(l=>l.model===props.line.model||form.value.members?.includes(l.model)).flatMap(l=>l.feeds??[]))
const alternatives=computed(()=>props.desk.lines.filter(l=>l.model!==props.line.model))
const busyReadOnly=computed(()=>review.value||!manage.value)
const steps=['商品定义','供给与售价','发布范围']
const active=ref(0)
const materialReady=computed(()=>!!(form.value.listing.display_name.trim() && form.value.listing.vendor.trim()))
const rule=computed({
  get:()=>form.value.fallback?.join(',')??'block',
  set:(v:string)=>{form.value.fallback=v.split(',') as Spec['fallback']}
})
const audiences = { public: '公开广场和登录客户', customers: '仅登录客户', preview: '内部预览' }
function summary(s: Spec) {
  return {
    '形态与版本': kinds[s.kind]+' · '+s.version,
    '展示名称': s.listing.display_name,
    '厂商':s.listing.vendor,
    '能力':s.listing.capabilities?.map(c=>caps[c]).join('、'),
    '组合方式':s.kind==='bundle'?{router:'路由选择',pipeline:'串行流水线',ensemble:'多模型汇总'}[s.combination]:undefined,
    '毛利告警阈值':s.kind==='bundle'?s.threshold_bps/100+'%':undefined,
    '成员':s.members?.join('、'),
    '套餐':s.plan_code,
    '上下文': s.listing.context_tokens,
    '输出上限':s.max_output,
    '绑定价目':'v'+s.price_version,
    '范围':audiences[s.audience]+' · '+s.rollout+'%',
    '公告':s.announcement
  }
}
const comparison = computed(() => {
  const original = props.line.live
  if(!original) return []
  const from=summary(original), to=summary(form.value)
  return (Object.keys(from) as Array<keyof typeof from>).filter(k=>from[k]!==to[k])
    .map(k=>({name:k, before:from[k]??'—', after:to[k]??'—'}))
})
function moveMember(index:number) {
  const members=form.value.members
  if(!members || index<1 || index>=members.length)return
  members.splice(index-1,2,members[index],members[index-1])
}
const kindsChanged=()=>{ form.value.members=[]; form.value.plan_code=''; form.value.fallback=['block'] }
const unit=(n?:number|null)=>n==null?'随基础价':formatUnitPrice(n)
const notes:Record<Op,string>={check:'已检查当前填写内容',save:'已保存草稿，原有版本保持不变',submit:'待另一位运营或管理员复核',approve:'已复核发布',reject:'已退回修改',withdraw:'已撤回，可继续编辑',retire:'已停止目录展示，请按迁移方案处理存量用户'}
async function send(action:Op,note:string) {
  const spec=clone(form.value)
  spec.max_output=spec.max_output||null
  spec.listing.context_tokens=spec.listing.context_tokens||null
  spec.listing.sort_order=spec.listing.sort_order||0
  const result=await unwrap(api.POST('/api/v1/catalog/products',{body:{model:props.line.model,revision:props.line.revision,action,note,
    spec:['approve','reject','withdraw'].includes(action)?undefined:spec}}))
  if(action!=='check')emit('changed',result)
  checked.value=result.problems??[]
  info.value=notes[action]
}
async function direct(action:'check'|'save') {
  fault.value='';busy.value=true
  try{await send(action,action==='check'?'校验配置':'保存商品资料')}catch(e){fault.value=errorText(e)}
  finally{busy.value=false}
}
</script>

<template>
  <div class="product">
    <div class="heading"><SButton variant="outline" @click="emit('back')">返回目录</SButton>
      <div><h2>{{line.model}}</h2><p>{{line.live ? '当前发布 ' + line.live.version : line.legacy ? '存量展示，待迁移' : '尚未正式发布'}} · 修订 {{line.revision}}</p><p v-if="!manage" class="text-muted-foreground">只读模式 · 如需调整上架配置，请联系有目录管理权限的运营人员。</p></div>
    </div>
    <div class="layout">
      <div class="ds-panel editor">
        <nav aria-label="上架配置步骤">
          <button v-for="(s,i) in steps" :key="s" :aria-pressed="active===i" @click="active=i">{{ i+1 }}　{{ s }}</button>
        </nav>
        <fieldset :disabled="busyReadOnly||busy" :title="!manage ? '仅可查看，请联系具备目录管理权限的运营人员修改' : review ? '复核期间不可编辑，退回后可修改' : busy ? '正在保存，请稍候' : undefined">
          <template v-if="active===0">
            <h3>商品形态</h3>
            <div class="options"><label v-for="(text,k) in kinds" :key="k"><input type="radio" v-model="form.kind" :value="k" @change="kindsChanged"/>{{text}}</label></div>
            <p>商品 ID 使用网关模型别名。组合需已部署并完成端到端试跑，套餐使用已审批额度。</p>
            <template v-if="form.kind==='bundle'">
              <label>组合方式<select v-model="form.combination"><option value="router">路由选择</option><option value="pipeline">串行流水线</option><option value="ensemble">多模型汇总</option></select></label>
              <h3>成员模型</h3>
              <div class="options"><label v-for="m in alternatives" :key="m.model"><input type="checkbox" v-model="form.members" :value="m.model"/>{{m.model}}</label></div>
              <ol>
                <li v-for="(name,i) in form.members" :key="name" class="options">
                  {{i+1}} · {{name}}
                  <SButton v-if="i>0" size="sm" variant="ghost" :aria-label="'上移 '+name" @click="moveMember(i)">上移</SButton>
                </li>
              </ol>
              <p>{{form.combination==='router'?'第一个成员负责选路，再调用一个执行成员。选路失败时使用首个执行成员。':form.combination==='pipeline'?'按所列顺序逐级完善答复。阶段异常时沿用最近的有效结果。':'成员并行生成候选答复，最多同时调用四个成员。'}}至少选两个不同成员。仅支持非流式文本对话，由组合别名汇总并计费。成员未产出时按有效阶段比例折算按次价。</p>
              <label>毛利告警阈值（%）<input type="number" min="-100" max="0" step="0.01" :value="form.threshold_bps/100" @input="form.threshold_bps=Math.round(($event.target as HTMLInputElement).valueAsNumber*100)"/></label>
              <p>默认低于 −15% 时告警，并在目录下方的组合分摊中提供保本价参考。改价需另行复核。</p>
            </template>
            <template v-if="form.kind==='plan'">
              <label>关联套餐<select v-model="form.plan_code" @change="form.members=[...(plan?.members??[])]"><option value="">请选择已发布套餐</option><option v-for="p in desk.plans" :key="p.code" :value="p.code">{{p.name}} · {{p.days}} 天 · {{formatMicros(p.price_micros)}}</option></select></label>
              <p v-if="plan">模型 {{plan.members.join('、')}} · 额度 {{plan.limits.join('、')}}</p>
              <label>超额处理说明<select v-model="rule"><option value="block">直接拦截</option><option value="pack,block">使用加量包，耗尽后拦截</option><option value="points,block">点数按量，耗尽后拦截</option><option value="pack,points,block">加量包 → 点数按量 → 拦截</option></select></label>
              <p>用于商品审核。实际扣减规则跟随钱包及订阅版本，发布前请核对两处配置。</p>
            </template>
            <h3>客户看到的信息</h3>
            <div class="fields">
              <label>展示名称<input v-model.trim="form.listing.display_name" maxlength="200"/></label>
              <label>厂商<input v-model.trim="form.listing.vendor" maxlength="100" placeholder="模型提供方"/></label>
              <label>发布版本<input v-model.trim="form.version" maxlength="80" placeholder="填写对外版本"/></label>
              <label>目录排序<input type="number" v-model.number="form.listing.sort_order" step="1"/></label>
            </div>
            <label>使用场景与限制<textarea rows="3" maxlength="2000" v-model.trim="form.listing.description"/></label>
            <label>接入文档<input type="url" v-model.trim="form.documentation" maxlength="500" placeholder="选填 HTTPS 地址"/></label>
            <h3>接口能力</h3>
            <div class="options"><label v-for="(title,k) in caps" :key="k"><input type="checkbox" v-model="form.listing.capabilities" :value="k"/>{{title}}</label></div>
            <div class="fields">
              <label>上下文长度（Token）<input type="number" min="1" v-model.number="form.listing.context_tokens" placeholder="跟随启用渠道"/></label>
              <label>声明最大输出（Token）<input type="number" min="1" v-model.number="form.max_output" placeholder="不额外声明"/></label>
            </div>
            <p>供接入方选择模型。实际请求上限由部署和网关策略限制，不能超过最小渠道上限。</p>
            <h3>输入模态</h3>
            <div class="options"><label v-for="(title,k) in {text:'文本',image:'图片',audio:'音频',documents:'文档列表'}" :key="k"><input type="checkbox" v-model="form.inputs" :value="k" :aria-label="'输入'+title"/>{{title}}</label></div>
            <h3>输出模态</h3>
            <div class="options"><label v-for="(title,k) in {text:'文本',audio:'音频',vector:'向量',scores:'相关性评分',image:'图片'}" :key="k"><input type="checkbox" v-model="form.outputs" :value="k" :aria-label="'输出'+title"/>{{title}}</label></div>
            <p>按已验证协议声明。向量接口接收文本并返回向量，重排接口接收查询和文档并返回评分。多模态对话需要同时勾选相应能力。</p>
            <h3>支持语言</h3>
            <div class="options"><label v-for="(title,k) in {zh:'中文',en:'英语',ja:'日语',multilingual:'多语言'}" :key="k"><input type="checkbox" v-model="form.languages" :value="k"/>{{title}}</label></div>
          </template>
          <template v-else-if="active===1">
            <h3>供给与验真</h3>
            <p>核查当前别名及成员的所有启用渠道。内部实验不会进入候选。试跑须使用当前价目且在 7 天内完成，对话渠道还需正式验真基线和通过的全量报告。本机自托管权重可凭匹配的本地实测记录在已登录体验组织内发布，不可公开。</p>
            <div v-for="feed in allFeeds" :key="feed.channel" class="feed">
              <strong>{{feed.channel}}</strong> · {{modeLabels[feed.mode]??feed.mode}} · {{feed.version}}
              <p>上游上下文 {{feed.limits??'未申报'}} · {{feed.kind==='large_chat'?'大模型':feed.kind==='small_chat'?'小模型':modeLabels[feed.mode]}}</p>
              <p :class="{warn:feed.status!=='ready'}">{{feed.reason}}</p>
            </div>
            <p v-if="!allFeeds.length" class="warn">暂无启用渠道。请先配置同名渠道并验证调用。</p>
            <label>授权凭据编号<input maxlength="160" v-model.trim="form.contract_ref" placeholder="合同或授权单编号，请勿输入密钥"/></label>
            <h3>报价绑定</h3>
            <label>价目版本<select v-model.number="form.price_version"><option v-if="form.price_version!==desk.version" :value="form.price_version" disabled>旧版 v{{form.price_version}}</option><option :value="desk.version">v{{desk.version}} · 每元 {{desk.points_per_yuan}} 点</option></select></label>
            <p>显示标准客户每百万 Token 的价格。组织专属价优先，点数按签约规则及每次用量换算。</p>
            <dl v-if="line.price_in!=null">
              <dt>输入</dt><dd>{{unit(line.price_in)}}</dd><dt>输出</dt><dd>{{unit(line.price_out)}}</dd>
              <dt>缓存命中</dt><dd>{{unit(line.price_hit)}}</dd><dt>缓存写入</dt><dd>{{unit(line.price_fill)}}</dd>
              <dt>按次收费</dt><dd>{{formatMicros(line.price_fixed??0)}}</dd>
            </dl>
            <p v-else class="warn">缺少标准售价，发布前须通过价目审批。</p>
          </template>
          <template v-else>
            <h3>目录灰度</h3>
            <div class="fields">
              <label>展示范围<select v-model="form.audience"><option value="public">公开广场和登录客户</option><option value="customers">仅登录客户</option><option value="preview">内部预览</option></select></label>
              <label>组织覆盖比例（%）<input type="number" min="1" max="100" v-model.number="form.rollout"/></label>
            </div>
            <p>按组织稳定分组。比例不足 100% 时不进入公开广场。此处控制目录曝光，实际流量灰度在渠道发布中调整。</p>
            <label>本次变更<textarea v-model.trim="form.release_notes" rows="3" maxlength="500" placeholder="说明版本、兼容性和受影响用户"/></label>
            <label>客户公告<textarea v-model.trim="form.announcement" rows="3" maxlength="600" placeholder="复核通过后随商品展示"/></label>
            <h3>迁移与下架</h3>
            <label>替代商品<select v-model="form.successor"><option value="">无替代</option><option v-for="m in alternatives.filter(x=>x.live || x.legacy)" :key="m.model" :value="m.model">{{m.model}}</option></select></label>
            <label>存量迁移方案<textarea v-model.trim="form.migration" rows="3" maxlength="600" placeholder="下架时必填。描述替代接入、剩余价值折算及时间窗口"/></label>
          </template>
        </fieldset>
      </div>
      <aside>
        <div class="ds-panel">
          <h3>目录预览</h3>
          <h2>{{form.listing.display_name||line.model}}</h2>
          <p>{{form.listing.vendor||'待填写厂商'}} · {{kinds[form.kind]}} · {{form.version||'待填写版本'}}</p>
          <p>{{form.listing.description||'暂无介绍'}}</p>
          <div class="chips"><span v-for="c in form.listing.capabilities" :key="c">{{caps[c]}}</span></div>
          <p v-if="form.announcement">{{form.announcement}}</p>
          <dl>
            <dt>绑定价目</dt><dd>{{line.price_in==null?'待定价':'v'+form.price_version}}</dd>
            <template v-if="line.price_in!=null && form.price_version===desk.version">
              <dt>输入</dt><dd>{{unit(line.price_in)}}</dd>
              <dt v-if="line.price_out">输出</dt><dd v-if="line.price_out">{{unit(line.price_out)}}</dd>
              <dt v-if="line.price_fixed">按次</dt><dd v-if="line.price_fixed">{{formatMicros(line.price_fixed)}}</dd>
            </template>
            <dt>供给就绪</dt><dd>{{allFeeds.filter(f=>f.status==='ready').length}} / {{allFeeds.length}} 条</dd>
            <dt>展示范围</dt><dd>{{audiences[form.audience]}} · {{form.rollout}}%</dd>
          </dl>
          <p v-if="form.price_version!==desk.version" class="warn">当前售价已更新。请在供给与售价中重新绑定并检查。</p>
        </div>
        <div v-if="comparison.length" class="ds-panel">
          <h3>与线上版本比较</h3>
          <dl v-for="d in comparison" :key="d.name">
            <dt>{{d.name}}</dt><dd><del>{{d.before || '—'}}</del><br>{{d.after || '—'}}</dd>
          </dl>
        </div>
        <div class="ds-panel">
          <h3>发布检查</h3>
          <p v-if="line.live?.kind==='bundle'">复核后，网关会在下一次同步时加载组合。请先核对分摊记录。如果提示绑定已变化，请刷新目录核查，避免重复提交。</p><p v-if="line.live_problems?.length" class="warn">线上版本需复查 · {{line.live_problems.join('，')}}</p>
          <p v-if="line.author">申请人 {{line.author}} · 修订 {{line.revision}}</p>
          <p v-if="line.message">{{line.message}}</p>
          <p v-if="info" role="status">{{info}}</p>
          <p v-if="!review && !materialReady" role="status">请在「商品定义」填写展示名称和厂商，再保存或检查配置。</p>
          <p v-if="fault" role="alert" class="warn">{{fault}}</p>
          <ul v-if="checked?.length"><li v-for="msg in checked" :key="msg" class="warn">{{msg}}</li></ul>
          <p v-else-if="checked && !review && line.status!=='retired'">配置通过检查。提交及复核时会再次校验。</p>
          <p v-else-if="review">请逐项复核资料、供给和发布范围。审批只发布申请时的内容。</p>
          <p v-else>核对资料、供给、售价与公告后，点击「检查配置」。通过后可提交复核。</p>
          <div class="actions links">
            <RouterLink v-if="can('channel:read')" to="/admin/channels">渠道配置 ↗</RouterLink>
            <RouterLink v-if="can('price_book:read')" to="/admin/price-books">价目表 ↗</RouterLink>
            <RouterLink v-if="can('maintenance:read')" to="/admin/runtime">验真记录 ↗</RouterLink>
          </div>
          <div v-if="manage" class="actions">
            <template v-if="!review">
              <SButton variant="outline" :disabled="busy||!materialReady" @click="direct('save')">保存草稿</SButton>
              <SButton variant="outline" :disabled="busy||!materialReady" @click="direct('check')">检查配置</SButton>
              <ActionDialog label="提交复核" :disabled="busy || !materialReady || checked?.length !== 0"
                blocked-reason="请先返回上架配置，检查资料、供给、售价和公告并处理未通过项。" description="将当前配置交由另一位有发布权限的员工审核。" :ready="materialReady && checked?.length===0" :action="(n:string)=>send('submit',n)"/>
              <ActionDialog v-if="(line.live||line.legacy)&&active===2" label="下架商品" color="destructive" description="停止目录展示，保留令牌和历史账目。公告、迁移方案与替代商品将通过站内信通知近 90 天使用方及关联在订组织。请勿填写内部资料。" :ready="!!(form.migration && form.announcement)" :action="(n:string)=>send('retire',n)"/>
            </template>
            <ActionDialog v-else-if="own" label="撤回申请" :action="(n:string)=>send('withdraw',n)"/>
            <template v-else>
              <ActionDialog label="退回修改" :action="(n:string)=>send('reject',n)"/>
              <ActionDialog label="复核发布" :action="(n:string)=>send('approve',n)"/>
            </template>
          </div>
        </div>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.product {font-size:14px;min-width:0;overflow-wrap:anywhere}
.layout {display:grid; grid-template-columns:minmax(0,1fr) minmax(260px,30%); gap:16px}
.heading,.actions,.options,.chips,nav {display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.heading {margin-bottom:18px}
h2{font-size:17px;font-weight:650}h3{font-weight:650;margin:4px 0 10px}
fieldset,aside .ds-panel {padding:20px;min-width:0}
fieldset {display:flex;flex-direction:column;gap:14px}
nav {border-bottom:1px solid hsl(var(--border));padding:0 18px;gap:20px}
nav button {padding:15px 0;border-bottom:2px solid transparent;cursor:pointer;font-weight:550}
nav button[aria-pressed=true] {color:hsl(var(--primary));border-color:currentColor}
p,li {font-size:13px;line-height:1.65;color:hsl(var(--muted-foreground));margin:5px 0}
.warn {color:#a65310}ul{padding-inline-start:16px;list-style:disc}
.fields {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
label {display:grid;gap:6px;font-size:13px;font-weight:550;min-width:0}
.options label {display:flex;align-items:center;cursor:pointer;font-weight:400}
.options input {accent-color:hsl(var(--primary))}
input:not([type=checkbox],[type=radio]),textarea,select {border:1px solid hsl(var(--border));border-radius:7px;padding:9px 11px;font:inherit;font-weight:400;width:100%;background:white}
input:focus,textarea:focus,select:focus {outline:2px solid hsl(var(--primary));outline-offset:1px}
textarea {resize:vertical}
aside {display:flex;flex-direction:column;gap:14px}
.chips span {background:#e8f5f4;color:#126662;padding:4px 8px;border-radius:5px;font-size:12px}
.actions {margin-top:14px;gap:8px}
.links {font-size:13px;color:hsl(var(--primary));gap:14px}
.feed {border-left:3px solid hsl(var(--primary));background:hsl(var(--muted));padding:10px 14px}
dl {display:grid;grid-template-columns:auto 1fr;font-size:13px;gap:8px;border-top:1px solid hsl(var(--border));padding-top:12px;margin-top:12px}
dd{text-align:right;font-variant-numeric:tabular-nums}
@media(max-width:1000px){.layout{grid-template-columns:minmax(0,1fr)}}
@media(max-width:620px){.fields{grid-template-columns:1fr}nav{gap:10px;font-size:13px}fieldset{padding:14px}}
</style>
