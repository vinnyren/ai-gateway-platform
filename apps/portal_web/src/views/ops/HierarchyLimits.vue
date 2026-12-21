<script setup lang="ts">
import {computed,ref} from 'vue'
import {useQuery} from '@tanstack/vue-query'
import {api, unwrap, errorText, type Schemas} from '../../api/client'
import {formatMicros,formatTime} from '../../format'
const props=defineProps<{limits:Schemas['AdmissionLimits'],editable:boolean,revision:number}>()
const query=useQuery({queryKey:computed(()=>['budget-snapshot',props.revision]),queryFn:()=>unwrap(api.GET('/api/v1/routing/governance')),retry:false})
const snap=computed(()=>query.data.value)
const levels={organization:'内控组织',team:'团队（部门）',project:'项目',key:'令牌'}
const periods={day:'每日',week:'每周',month:'每月',year:'每年'}
const tree=computed(()=>snap.value?.targets??[])
const name=(id?:string|null)=>id?(tree.value.find(r=>r.id===id)?.name??id):'全部内控部门'
const messages:Record<string,string>={allowed:'允许',ip_not_allowed:'来源受限',attribution_required:'未归属，已拦截',region_not_allowed:'地区不符',outside_access_hours:'时段受限',endpoint_not_allowed:'接口受限'}
const eventType=ref('all')
const events=computed(()=>(snap.value?.events??[]).filter(r=>eventType.value==='all'||(eventType.value==='denied'?r[3]!=='allowed':r[3]===eventType.value)))
function addCap(){(props.limits.ceilings??=[]).push({level:'organization',period:'month',micros:100000000,subject:null,thresholds:[70,85,95]})}
function addNet(){(props.limits.networks??=[]).push({code:'',cidr:''})}
</script>
<template>
  <section class="work-panel block-panel">
    <div class="bar"><h2>内控四级预算</h2>
      <SButton type="button" variant="outline" size="sm" :loading="query.isFetching.value" @click="query.refetch()">刷新预算执行</SButton>
    </div>
    <p>每次部署同时检查组织、部门、项目和令牌额度。任一层余额不足即拒绝。北京时间零点按自然周期重置，周一开始新一周。已用含在途预留，未上报用量的请求保留预留。</p>
    <SAlert v-if="query.error.value" color="destructive" :description="errorText(query.error.value)"/>
    <div v-if="snap?.counters?.length" class="meters">
      <div v-for="({cap:c,used:n},i) in snap.counters" :key="i">
        <strong>{{levels[c.level]}} · {{name(c.subject)}}</strong>
        <progress :value="n" :max="c.micros"></progress>
        <span>{{periods[c.period]}}　{{formatMicros(n)}} / {{formatMicros(c.micros)}} · {{Math.floor(n*100/c.micros)}}%</span>
      </div>
    </div>
    <p v-else>{{snap?.counters?'当前发布版本未配置联动额度。':'暂无网关计数，不能据此判断余额。'}}</p>
    <fieldset :disabled="!editable">
      <div v-for="(cap,i) in limits.ceilings" :key="i" class="fields rule">
        <label>预算层级<select v-model="cap.level" @change="cap.subject=null">
          <option v-for="(s,k) in levels" :key="k" :value="k">{{s}}</option>
        </select></label>
        <label v-if="cap.level!=='organization'">预算主体<select required v-model="cap.subject">
          <option disabled :value="null">选择范围</option>
          <option v-if="cap.subject && !tree.some(t=>t.id===cap.subject)" :value="cap.subject">已失效 · {{cap.subject}}</option>
          <option v-for="t in tree.filter(t=>t.level===cap.level)" :value="t.id" :key="t.id">{{t.name}}</option>
        </select></label>
        <label>预算周期<select v-model="cap.period"><option v-for="(s,k) in periods" :key="k" :value="k">{{s}}</option></select></label>
        <label>周期额度（元）<input type="number" min="0.000001" max="1000000000" step="0.000001" required :value="cap.micros/1000000" @input="cap.micros=Math.round(Number(($event.target as HTMLInputElement).value)*1000000)"></label>
        <fieldset v-if="cap.level==='team'" class="flex flex-wrap gap-2">
          <legend>团队结算预警（%）</legend>
          <label v-for="(v,j) in (cap.thresholds ?? [70,85,95])" :key="j">第{{j+1}}级
            <input type="number" min="1" max="100" step="1" :value="v" required @input="(cap.thresholds ??= [70,85,95])[j] = Number(($event.target as HTMLInputElement).value)" />
          </label>
          <small>从小到大设置。每期每级通知一次，管理员在部门页查收。已结算金额触发提醒，在途预留只参与拦截。</small>
        </fieldset>
        <SButton v-if="editable" type="button" variant="ghost" size="sm" @click="limits.ceilings?.splice(i,1)">移除联动额度</SButton>
      </div>
      <SButton v-if="editable" type="button" size="sm" variant="outline" @click="addCap">添加联动额度</SButton>
      <div class="switches"><label><input v-model="limits.require_project" type="checkbox">拒绝无项目归属的内控请求</label></div>
      <p>开启前核对现有令牌。被拦截的请求不转发、不计费，请在部门页重新签发带项目的令牌。</p>
      <div class="bar subsection"><h2>访问地域映射</h2>
        <SButton v-if="editable" type="button" variant="outline" size="sm" @click="addNet">添加地域网段</SButton>
      </div>
      <p>按可信来源地址匹配令牌所允许的地区。配置生效后整表替代部署映射，网段不得交叉。未命中时拒绝有地域限制的令牌。清空后恢复原部署映射。</p>
      <div v-for="(net,i) in limits.networks" :key="i" class="fields rule">
        <label>地区编码<input required v-model.trim="net.code" maxlength="24" placeholder="CN_BJ"></label>
        <label>地域网段<input required v-model.trim="net.cidr" placeholder="192.0.2.0/24"></label>
        <SButton v-if="editable" type="button" size="sm" variant="ghost" @click="limits.networks?.splice(i,1)">移除地域网段</SButton>
      </div>
    </fieldset>
    <details>
      <summary>归属与访问记录</summary>
      <p v-if="snap?.counters">今日有项目 {{snap.matched??0}} 次 · 未归属拦截 {{snap.unassigned??0}} 次。仅在强制归属开启时统计。本表保留 24 小时内最近 200 条样本。</p>
      <label>筛选访问结果<select v-model="eventType"><option value="all">全部结果</option><option value="denied">全部拒绝</option><option value="attribution_required">未归属隔离</option></select></label>
      <p v-for="([at,token,region,reason],i) in events" :key="i">{{formatTime(at)}} · {{name(token)}} · {{region}} · {{messages[reason]??reason}}</p>
      <p v-if="!events.length">尚无匹配的样本。</p>
    </details>
  </section>
</template>
<style scoped>
@import "./routing-fields.css";
fieldset{padding:0;border:none;min-width:0;display:grid;gap:12px}
.meters{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(235px,100%),1fr));gap:12px}
.meters>div{padding:12px;border:1px solid hsl(var(--border));border-radius:10px;display:grid;gap:6px;font-size:13px;overflow-wrap:anywhere}
progress{accent-color:hsl(var(--primary));width:100%;height:9px}
summary{cursor:pointer;font-weight:600}
</style>
