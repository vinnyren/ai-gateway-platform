<script setup lang="ts">
/** 模型广场上架：价目表里有售价的模型才能上架，展示信息在这里维护。 */
import { computed, reactive, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useLatestPriceBook, useStaff } from '../../staff/perms'

type Listing = Schemas['ModelListingOut']
type Capability = NonNullable<Schemas['ModelListingIn']['capabilities']>[number]

const CAPABILITIES: Record<Capability, string> = {
  chat: '对话',
  vision: '图像理解',
  tools: '工具调用',
  reasoning: '深度思考',
  json: '结构化输出',
  embedding: '向量',
  rerank: '重排',
  audio: '语音'
}

const queryClient = useQueryClient()
const { can } = useStaff()
const listings = useQuery({ queryKey: ['model-listings'], queryFn: () => unwrap(api.GET('/api/v1/model-listings')) })
const { content } = useLatestPriceBook(() => can('price_book:read'))

interface Row {
  model: string
  listing: Listing | null
}
const rows = computed<Row[]>(() => {
  const listed = new Map((listings.data.value ?? []).map(l => [l.model, l]))
  const models = new Set([...Object.keys(content.value?.models ?? {}), ...listed.keys()])
  return [...models].sort().map(model => ({ model, listing: listed.get(model) ?? null }))
})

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
  const retrieval = (value: Capability) => value === 'embedding' || value === 'rerank'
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
const priced = (model: string) => model in (content.value?.models ?? {})
const filter = ref('')
const visible = computed(() => rows.value.filter(r => !filter.value.trim() || r.model.includes(filter.value.trim())))

const columns = [
  { accessorKey: 'model', header: '模型' },
  { accessorKey: 'listing', header: '展示信息' },
  { accessorKey: 'status', header: '状态' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">模型上架</h1>
      <p class="text-sm text-muted-foreground">价目表中有售价的模型可在模型广场展示；隐藏后客户看不到，但已有令牌仍可调用。</p>
    </div>
    <SInput v-model="filter" placeholder="筛选模型" class="w-64" aria-label="筛选模型" clearable />
    <SAlert v-if="listings.isError.value" color="destructive" :description="errorText(listings.error.value)" />
    <STable :columns="columns" :data="visible" :row-key="(row: Row) => row.model" :multiple="false">
      <template #model="{ row }">
        <code class="text-sm">{{ row.model }}</code>
        <STag v-if="content && can('price_book:read') && !priced(row.model)" class="ml-1" size="xs" color="warning" variant="soft" content="价目表无售价" />
      </template>
      <template #listing="{ row }">
        <div v-if="row.listing" class="flex flex-col text-sm">
          <span>{{ row.listing.display_name }} · {{ row.listing.vendor }}</span>
          <span class="text-xs text-muted-foreground">
            {{ row.listing.capabilities.map((c: string) => CAPABILITIES[c as Capability] ?? c).join('、') }} · 排序 {{ row.listing.sort_order }} ·
            {{ formatTime(row.listing.updated_at) }}
          </span>
        </div>
        <span v-else class="text-muted-foreground">未维护</span>
      </template>
      <template #status="{ row }">
        <div class="flex items-center gap-2">
          <STag
            size="sm"
            variant="soft"
            :color="!row.listing ? 'secondary' : row.listing.hidden ? 'warning' : 'success'"
            :content="!row.listing ? '未上架' : row.listing.hidden ? '已隐藏' : '展示中'"
          />
          <ActionDialog
            v-if="can('catalog:manage')"
            :label="row.listing ? '编辑' : '上架'"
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
            <label class="flex items-center gap-2 text-sm"><SSwitch v-model="form.hidden" />在模型广场隐藏</label>
          </ActionDialog>
        </div>
      </template>
    </STable>
  </section>
</template>
