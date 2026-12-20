<script setup lang="ts">
import { computed, ref } from 'vue'

const props = defineProps<{
  customers: Record<string,string>
  editable: boolean
  count?: number | null
}>()
const selected = defineModel<string[]>({required:true})
const filter = ref('')
const options = computed(() => [...new Set([...selected.value, ...Object.keys(props.customers)])]
  .filter(id => (props.customers[id] ?? '').includes(filter.value) || id.includes(filter.value)))
</script>
<template>
  <fieldset>
    <legend>语义缓存授权范围</legend>
    <p>网关当前授权 {{ count ?? '未上报' }} 个主体（含部署侧登记）。请仅勾选已有授权的客户，并在变更原因中注明授权依据。未授权请求将直接推理。</p>
    <label>查找客户组织<input v-model.trim="filter" type="search" placeholder="组织名称或 ID" /></label>
    <p v-if="!options.length">没有匹配的组织。请确认组织已开户且你有客户查看权限。</p>
    <div class="choices">
      <label v-for="id in options" :key="id">
        <input type="checkbox" v-model="selected" :value="id" :disabled="!editable" />
        {{ customers[id] ?? '已登记，当前不可见' }} · {{ id }}
      </label>
    </div>
    <p>取消勾选并经另一人批准后，撤销本策略授权。部署侧另行登记的主体需在原登记处撤回。</p>
  </fieldset>
</template>
<style scoped>
.choices { max-height: 14rem; overflow: auto; }
.choices label { display: flex; align-items: center; gap: .5rem; padding: .4rem; overflow-wrap: anywhere; }
.choices input { flex: none; width: 1rem; }
</style>
