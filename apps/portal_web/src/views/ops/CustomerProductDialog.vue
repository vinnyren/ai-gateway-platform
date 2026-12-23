<script setup lang="ts">
import { computed, ref } from 'vue'
import { api, unwrap, type Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'

const props = defineProps<{
  detail: Schemas['ManagementDetail']
  target: Schemas['ManagedOrganization'] | Schemas['ManagedMember'] | Schemas['ManagedGroup']
}>()
defineEmits<{ saved: [] }>()
const mode = ref<'inherit' | 'allow' | 'block'>('inherit')
const selected = ref<string[]>([])
const version = ref(0)
const search = ref('')
const targetName = computed(() => 'display_name' in props.target ? props.target.display_name : props.target.name)
const inherited = computed(() => {
  const target = props.target
  const limits = [props.detail.org.product_models]
  if ('customer_team_id' in target) {
    limits.push(props.detail.teams.find(t => t.id === target.customer_team_id)?.product_models ?? null)
  }
  return props.detail.products.filter(p => target.id === props.detail.org.id ||
    limits.every(l => l === null || l.includes(p.model)))
})
const matches = computed(() => inherited.value.filter(p =>
  (p.name + ' ' + p.model).toLowerCase().includes(search.value.toLowerCase())))
const permitted = (name: string) => inherited.value.some(p => p.model === name)
const packs = computed(() => props.detail.packs.filter(p => p.models.every(permitted)))
const inactive = computed(() => selected.value.filter(id => !permitted(id)))
const effective = computed(() => mode.value === 'block' ? [] :
  inherited.value.filter(p => mode.value === 'inherit' || selected.value.includes(p.model)))
function prepare() {
  const raw = props.target.product_models
  mode.value = raw === null ? 'inherit' : raw.length ? 'allow' : 'block'
  version.value = props.target.product_version
  selected.value = [...(raw ?? [])]
  search.value = ''
}
async function save(note: string) {
  await unwrap(api.PUT('/api/v1/customer-management/{org_id}/products/{subject_id}', {
    params: { path: { org_id: props.detail.org.id, subject_id: props.target.id } },
    body: { note, expected_version: version.value,
      models: mode.value === 'inherit' ? null : mode.value === 'block' ? [] : selected.value },
  }))
}
</script>

<template>
  <ActionDialog label="产品授权" :title="'产品授权 · ' + targetName" :action="save" @open="prepare" @done="$emit('saved')"
    :ready="mode !== 'allow' || (selected.length > 0 && selected.length <= 500 && !inactive.length)"
    blocked-reason="请选取 1 至 500 个可用产品，并移除已失效的选项。"
    description="组织、团队、个人与 Key 的范围取交集。配置同步后适用于新旧 Key。组合模型只授权产品入口，点点由组织统一支付。">
    <label class="grid gap-1">授权方式
      <select v-model="mode">
        <option value="inherit">{{ target.id === detail.org.id ? '跟随上架范围' : '继承上级范围' }}</option>
        <option value="allow">仅允许所选产品</option>
        <option value="block">暂停全部产品</option>
      </select>
    </label>
    <template v-if="mode === 'allow'">
      <div v-if="packs.length" class="flex flex-wrap gap-1">
        <small class="w-full">按点点套餐添加模型。只复制当前清单，订阅和扣款需另行操作。</small>
        <SButton v-for="pack in packs" :key="pack.name" type="button" variant="outline" size="xs"
          @click="selected = [...new Set([...selected, ...pack.models])]">＋ {{ pack.name }}</SButton>
      </div>
      <div v-if="inactive.length" class="text-destructive break-all">
        已下架或不在上级范围内的产品有 {{ inactive.join('、') }}
        <SButton size="xs" type="button" variant="ghost" @click="selected = selected.filter(permitted)">移除失效选项</SButton>
      </div>
      <input v-model.trim="search" type="search" aria-label="查找产品" placeholder="按名称或模型 ID 查找" />
      <div class="grid gap-2 max-h-48 overflow-auto">
        <label v-for="p in matches" :key="p.model" class="choice">
          <input type="checkbox" :value="p.model" v-model="selected">
          <span>{{ p.name }} <small>{{ p.kind === 'bundle' ? '组合模型' : p.kind === 'plan' ? '套餐' : '单模型' }} · {{ p.model }}</small></span>
        </label>
        <small v-if="!matches.length">{{ inherited.length ? '没有匹配的产品' : '暂无上架且已获上级授权的产品' }}</small>
      </div>
    </template>
    <p class="break-all text-sm" aria-live="polite">授权范围内共 {{ effective.length }} 个产品
      <span v-if="effective.length"> · {{ effective.map(p => p.model).join('、') }}</span>
      <strong v-if="mode === 'block'" class="text-destructive">保存后所有相关 Key 将暂停调用。</strong>
    </p>
  </ActionDialog>
</template>

<style scoped>
.choice { display: flex; align-items: center; gap: .5rem; overflow-wrap: anywhere; }
.choice input { width: auto; }
.choice small { display: block; opacity: .8; }
</style>
