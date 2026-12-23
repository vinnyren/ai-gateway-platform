<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { session } from '../../auth'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import '../AlertControls.css'

const props = defineProps<{channelId:string; ready:boolean}>()
const emit = defineEmits<{updated:[]}>()
const path = {channel_id:props.channelId}
const visible = ref(false)
const query=useQuery({
  queryKey:['probe-items',props.channelId], enabled:visible,
  queryFn:()=>unwrap(api.GET('/api/v1/integrations/probes/{channel_id}/items',{params:{path}}))
})
const board=query.data
const banks={F:'指纹',C:'能力',S:'统计',R:'一致性',E:'反规避'}
const levels:Record<string,string>={easy:'基础',medium:'进阶',hard:'高难'}
const stages:Record<string,string>={review:'待初审',final:'待终审',approved:'已生效',rejected:'已驳回'}
const bank=ref('F')
const selected=ref('')
const list=computed(()=>board.value?.items.filter(q=>q.key.startsWith(bank.value))??[])
const current=computed(()=>list.value.find(q=>q.key===selected.value)??list.value[0])
const prompt=ref('')
const a=ref(12)
const b=ref(20)
const pending=(row:Schemas['BankRevision'])=>['review','final'].includes(row.phase)
const canReview=(row:Schemas['BankRevision'])=>![row.author,row.reviewer].includes(session.user?.profile.sub??'')
const canEdit=computed(()=>props.ready && !board.value?.history.some(h=>pending(h)&&h.item===current.value?.key))
async function edit(note:string){
  await unwrap(api.POST('/api/v1/integrations/probes/{channel_id}/items',{
    params:{path},body:{item:current.value.key,dataset:board.value!.dataset,note,prompt:prompt.value,a:a.value,b:b.value}
  }))
  await query.refetch()
}
async function review(id:number,approve:boolean,note:string){
  const result=await unwrap(api.POST('/api/v1/integrations/probes/{channel_id}/items/{edit_id}/review',{
    params:{path:{...path,edit_id:id}},body:{approve,note}
  }))
  await query.refetch()
  if(result==='approved') emit('updated')
}
</script>

<template>
  <details class="alert-controls mt-2 border-t" @toggle="visible=($event.target as HTMLDetailsElement).open">
    <summary>在线题库与审题</summary>
    <div v-if="visible" class="content">
      <SAlert v-if="query.error.value" color="destructive" :description="errorText(query.error.value)" />
      <SSpinner v-if="query.isPending.value" />
      <template v-if="board && current">
        <p class="help">当前渠道 · {{ board.dataset }} · 共 {{board.items.length}} 题。反规避库每月替换 160 题，一致性库保留重复题。其余修改仅适用本月，审核生效后须重新建档并复测。</p>
        <div class="choices">
          <select aria-label="题库分类" v-model="bank">
            <option v-for="(name,key) in banks" :key="key" :value="key">{{ key }} · {{name}}</option>
          </select>
          <select aria-label="题号" :value="current.key" @change="selected=($event.target as HTMLSelectElement).value">
            <option v-for="q in list" :key="q.key" :value="q.key">{{q.key}}{{q.difficulty?' · '+levels[q.difficulty]:''}}</option>
          </select>
          <ActionDialog v-if="!['R','E'].includes(bank)" label="修改题目" :disabled="!canEdit" @open="prompt=current.prompt"
            :ready="bank==='C' || (prompt.trim().length>=3 && prompt.trim()!==current.prompt)"
            :action="edit" description="指纹题和统计题需另一人复核，能力题还需第三人终审。题面请勿包含敏感信息。">
            <div v-if="bank==='C'" class="alert-fields">
              <label>整数 a<input type="number" min="1" max="999" required v-model.number="a" /></label>
              <label>整数 b<input type="number" min="1" max="999" required v-model.number="b" /></label>
              <p class="wide">保留原难度，自动核算标准答案。{{current.difficulty==='hard'?'(a × a + b) 除以 97 的余数':current.difficulty==='medium'?'a × b − 9':'a + b'}}</p>
            </div>
            <label v-else>新题面<STextarea v-model="prompt" :maxlength="500" /></label>
          </ActionDialog>
          <SButton size="sm" variant="ghost" @click="query.refetch()">刷新审题队列</SButton>
        </div>
        <p>{{current.key}} · {{current.prompt}}</p>
        <p class="help">本月审题记录 · 待审优先，最多显示 100 条</p>
        <p v-if="!board.history.length">暂无修改记录</p>
        <article v-for="h in board.history" :key="h.id">
          <div>
            <strong>{{h.item}} · {{stages[h.phase]}}</strong>
            <p>{{h.prompt}} <span v-if="h.expected!=null"> · 答案 {{h.expected}}</span></p>
            <small>{{formatTime(h.created_at)}} · 提交人 {{h.author}} · 初审 {{h.reviewer??'—'}} · 终审 {{h.final_reviewer??'—'}}</small>
          </div>
          <div v-if="ready && pending(h)" class="choices">
            <small v-if="!canReview(h)">等待其他管理员复核</small>
            <template v-else>
              <ActionDialog label="审题通过" :description="h.item.startsWith('C') && h.phase==='review'?'通过后将交第三人终审。':'发布题目将使旧题集基准失效。'"
                :action="(note:string)=>review(h.id,true,note)" />
              <ActionDialog label="驳回修改" color="warning" :action="(note:string)=>review(h.id,false,note)" />
            </template>
          </div>
        </article>
      </template>
    </div>
  </details>
</template>
