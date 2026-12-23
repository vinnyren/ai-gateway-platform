<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, unwrap } from '../api/client'

const props = defineProps<{ label: string, hint: string, orgId?: string | null }>()
const model = defineModel<string>({required:true})
const listId = useId()
const split = (raw: string) => raw.split(/[，,\s]+/).filter(Boolean)
const rows = ref<string[]>([])
const choices = useQuery({
  queryKey: computed(() => ['marketplace', 'model-scope', props.orgId]),
  queryFn: () => props.orgId
    ? unwrap(api.GET('/api/v1/customer-orgs/{org_id}/marketplace', {params:{path:{org_id:props.orgId}}}))
    : unwrap(api.GET('/api/v1/marketplace')),
  staleTime: 60000
})

function emitRows() {
  model.value = [...new Set(rows.value.map(x => x.trim()).filter(Boolean))].join(',')
}
watch(model, value => {
  if (value && value === rows.value.map(x => x.trim()).filter(Boolean).join(',')) return
  const items = split(value)
  rows.value = items.length ? items : ['']
}, { immediate:true })
function remove(i: number) {
  rows.value.splice(i,1)
  if(!rows.value.length) rows.value.push('')
  emitRows()
}
function input(i:number, event:Event) {
  rows.value[i] = (event.target as HTMLInputElement).value
  emitRows()
}
function invalid(i:number) {
  const item = rows.value[i].trim()
  if (!item && rows.value.length > 1) return '请选择模型或移除空行'
  if (split(item).length > 1 || /[,，]/.test(item)) return '一行只能填写一个模型'
  if (rows.value.findIndex(x=>x.trim()===item)!==i) return '模型已选择'
  return ''
}
const vValidity = (el:HTMLInputElement, binding:{value:string}) => el.setCustomValidity(binding.value)
</script>
<template>
  <div class="flex min-w-0 flex-col gap-1 text-sm" role="group" :aria-label="label+'设置'">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <span>{{ label }}</span>
      <SButton type="button" size="xs" variant="outline" :disabled="rows.some((_,i)=>!!invalid(i)) || !rows.at(-1)?.trim()" @click="rows.push('')">增加模型</SButton>
    </div>
    <datalist :id="listId">
      <option v-for="m in choices.data.value?.models" :key="m.model" :value="m.model">{{ m.display_name }}</option>
    </datalist>
    <div v-for="(item,i) in rows" :key="i">
      <div class="flex items-center gap-1">
        <input class="w-36 min-w-0 flex-1 rounded border bg-card p-2" :list="listId" :value="item" :aria-label="i?label+' '+(i+1):label"
          placeholder="选择或输入模型 ID" maxlength="200" autocomplete="off"
          v-validity="invalid(i)" @input="input(i,$event)" />
        <SButton type="button" size="xs" variant="ghost" v-if="rows.length>1" @click="remove(i)">移除模型</SButton>
      </div>
      <small class="text-destructive" v-if="invalid(i)">{{ invalid(i) }}</small>
    </div>
    <small class="text-muted-foreground">{{ hint }}</small>
  </div>
</template>
