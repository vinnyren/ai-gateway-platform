<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useStaff } from '../../../staff/perms'
import { available, type Routing } from './api'
import { usePlans, paths } from './usePlans'

const { config, manage, busy, save, error, message, invoke } = usePlans()
const { can } = useStaff()
const route = useRoute()
const props = defineProps<{ routes?: Record<string, Routing> | null }>()
const editing = ref('')
const draft = ref({ alias: '', enabled: false, revision: 0 })
function edit(id: string) {
  const c = config.value!
  draft.value = { ...(c.routes[id] ?? { alias: id.slice(4), enabled: true }), revision: c.revision }
  editing.value = id
  message.value = ''
}
const first = computed(() => (route.query.target ? 'exp/' + route.query.target : ''))
const bindings = computed(() =>
  Object.entries({
    ...Object.fromEntries(
      Object.keys(config.value?.models ?? {}).map((alias) => ['exp/' + alias, { alias, enabled: false }])
    ),
    ...props.routes
  }).sort(([a], [b]) => Number(b === first.value) - Number(a === first.value))
)
watch(first, () => (editing.value = ''))
async function submit() {
  const { alias, enabled, revision } = draft.value
  if (await save({ target: editing.value, alias, enabled }, revision)) editing.value = ''
}
</script>
<template>
  <section v-if="config && props.routes" class="work-panel p-4 grid gap-3 min-w-0" aria-label="个人套餐路由">
    <div class="flex gap-3 items-center flex-wrap">
      <h2 class="font-semibold">个人套餐路由</h2>
      <STag variant="outline" size="sm" content="仅内部" /><span>配置 v{{ config.routeVersion }}</span>
    </div>
    <p class="text-muted-foreground">
      单一目标，保存后立即生效。停用渠道或下架模型会阻止调用。失败不重试，不使用下方全局故障切换。
    </p>
    <p v-if="!bindings.length">
      <RouterLink class="text-primary" to="/admin/catalog">添加模型并内部上架</RouterLink> 后可在此创建路由。
    </p>
    <div v-else class="overflow-x-auto">
      <table class="w-full text-left">
        <thead>
          <tr>
            <th>路由名</th>
            <th>目标模型</th>
            <th>渠道</th>
            <th>状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="[id, r] in bindings" :key="id" :class="{ 'bg-muted': id === first }">
            <td>
              <code>{{ id }}</code>
            </td>
            <td>{{ config.models[r.alias].model }}</td>
            <td>{{ config.models[r.alias].provider }}</td>
            <td>
              {{
                !props.routes?.[id]
                  ? '未创建'
                  : !r.enabled
                    ? '已停用'
                    : !available(config, r.alias)
                      ? '目标不可用'
                      : '已启用'
              }}
            </td>
            <td>
              <div class="flex gap-3 items-center">
                <SButton
                  v-if="manage && can('integration:manage') && config.channels[id.slice(4)].mine"
                  variant="outline"
                  size="sm"
                  @click="edit(id)"
                  >{{ props.routes?.[id] ? '编辑路由' : '创建路由' }}</SButton
                >
                <RouterLink
                  v-if="invoke && r.enabled && available(config, r.alias)"
                  class="text-primary"
                  :to="paths.play(id)"
                  >Playground</RouterLink
                >
                <RouterLink v-else class="text-primary" :to="paths.catalog(r.alias)">上架设置</RouterLink>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="!editing && (message || error)" role="status">{{ error || message }}</p>
    <SDialog
      :open="!!editing"
      title="编辑路由"
      @update:open="
        (open: boolean) => {
          if (!open) editing = ''
        }
      "
    >
      <form v-if="editing" class="grid gap-4" @submit.prevent="submit">
        <code>{{ editing }}</code>
        <label
          >目标模型<select v-model="draft.alias" class="block rounded border w-full p-2">
            <option
              v-for="(m, key) in config.models"
              :key="key"
              :value="key"
              :disabled="!config.channels[key].mine || !available(config, key)"
            >
              {{ m.model }} · {{ m.provider }}{{ available(config, key) ? '' : ' · 不可用' }}
            </option>
          </select></label
        >
        <label class="flex items-center gap-2"
          ><input v-model="draft.enabled" type="checkbox" />启用路由</label
        >
        <p>路由名保持不变。提交前请核对实际目标与使用的个人套餐。</p>
        <p role="alert" v-if="error">{{ error }}</p>
        <SButton type="submit" :loading="busy">保存路由</SButton>
      </form>
    </SDialog>
  </section>
  <p v-else-if="error" role="alert">{{ error }}</p>
</template>
<style scoped>
td,
th {
  padding: 10px;
  white-space: nowrap;
  border-bottom: 1px solid hsl(var(--border));
}
th {
  background: hsl(var(--muted));
  font-weight: 500;
}
</style>
