<script setup lang="ts">
import { ref } from 'vue'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { useStaff } from '../../staff/perms'
const { can } = useStaff()
const props = defineProps<{ kind: Schemas['CustomerChange']['kind']; identity: string }>()
const pending = ref(false)
const id = ref('')
const error = ref('')
const results = ref<Schemas['CustomerCharge'][]>()
async function inspect() {
  pending.value = true
  error.value = ''
  const call = id.value
  try {
    const charges = await unwrap(api.POST('/api/v1/downstream/charges', {
      body: { entity_id: props.identity, kind: props.kind, call_id: call }
    }))
    if (id.value === call) results.value = charges
  } catch (e) {
    error.value = errorText(e)
  } finally {
    pending.value = false
  }
}
</script>
<template>
  <form v-if="can('observability:read')" class="grid gap-2 border-t pt-3" @submit.prevent="inspect">
    <label>请求 ID<input v-model.trim="id" placeholder="请求或网关调用编号" maxlength="160" @input="results = undefined" /></label>
    <SButton type="submit" size="sm" variant="outline" :loading="pending" :disabled="!id">查询单笔费用</SButton>
    <p v-if="error" class="text-destructive">{{ error }}</p>
    <p v-if="results?.length === 0">当前客户下未查到该请求，近期用量可能尚未入账。</p>
    <p v-for="(item, index) in results" :key="index">{{ item.model }} · {{ item.tokens }} Token · {{ item.spend }} 元 · {{ item.duration_ms ?? '—' }} ms · {{ item.status }}</p>
  </form>
</template>
