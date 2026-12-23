<script setup lang="ts">
/** 内容调阅（方案 P1-7）：按调用 ID 申请，审批通过后可查看一次解密内容，全程留痕。 */
import { computed, reactive, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { flattenTree } from '../../staff/departments'
import FieldReview from '../../staff/FieldReview.vue'
import { staffStatus, statusColor } from '../../staff/labels'
import { useStaff } from '../../staff/perms'

type Approval = Schemas['ApprovalOut']
type Purpose = Schemas['AccessPurpose']

const PURPOSES: Record<Purpose, string> = { regulator: '监管调取', moderation_review: '内容安全复核', owner_request: '部门负责人申请' }

const { can, me } = useStaff()
const custody = useQuery({
  queryKey: ['content-archive','custody'],
  enabled: computed(() => can('content:request_access')),
  queryFn: () => unwrap(api.GET('/api/v1/content-archive/custody')),
})
const archive = computed(() => custody.data.value)
const departments = useQuery({ queryKey: ['departments'], queryFn: () => unwrap(api.GET('/api/v1/departments')) })
const deptItems = computed(() =>
  flattenTree(departments.data.value ?? [])
    .filter(n => n.dept.retain_content)
    .map(n => ({ label: n.dept.name, value: n.dept.id }))
)
const approvals = useQuery({ queryKey: ['approvals', 'all'], queryFn: () => unwrap(api.GET('/api/v1/approvals')) })
const mine = computed(() => (approvals.data.value ?? []).filter(a => a.type === 'content_access' && a.maker === me.data.value?.subject))

const form = reactive({ allow_export: false, department_id: '', call_id: '', day: '', purpose: 'owner_request' as Purpose })
async function request(reason: string) {
  await unwrap(
    api.POST('/api/v1/content-access-requests', {
      body: { allow_export: form.allow_export, department_id: form.department_id, call_id: form.call_id.trim(), day: form.day, purpose: form.purpose, reason }
    })
  )
  await approvals.refetch()
}

// 审批单 target_id 写作「部门 id/日期/调用 ID」
const target = (a: Approval) => {
  const [, day = '', ...rest] = a.target_id.split('/')
  return { day, call_id: rest.join('/') }
}

const content = ref<{ id: string; value: unknown } | null>(null)
const readError = ref<string | null>(null)
const receipt = ref<{password:string;sha256:string}|null>(null)
const exporting = ref(false)
async function exportPackage(approval_id:string) {
  if(exporting.value || receipt.value) return
  exporting.value = true
  readError.value = null
  try {
    const file = await unwrap(api.POST('/api/v1/content-access/{approval_id}/evidence', {params:{path:{approval_id}}}))
    const bytes = Uint8Array.from(atob(file.archive), c=>c.charCodeAt(0))
    const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('')
    if(digest!==file.sha256) throw new Error('取证包校验失败')
    const link=document.createElement('a')
    link.href=URL.createObjectURL(new Blob([bytes],{type:'application/zip'}))
    link.download='evidence-'+approval_id+'.zip'
    link.click()
    setTimeout(()=>URL.revokeObjectURL(link.href),5000)
    receipt.value={password:file.password,sha256:digest}
  } catch(e) { readError.value=errorText(e) }
  finally {exporting.value=false}
}
async function read(a: Approval) {
  readError.value = null
  try {
    content.value = { id: a.id, value: await unwrap(api.GET('/api/v1/content-access/{approval_id}', { params: { path: { approval_id: a.id } } })) }
  } catch (e) {
    readError.value = errorText(e)
  }
}

const columns = [
  { accessorKey: 'payload', header: '调用' },
  { accessorKey: 'reason', header: '理由' },
  { accessorKey: 'created_at', header: '申请时间' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'id', header: '' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <details v-if="can('content:request_access')" class="ds-panel p-4 text-sm">
      <summary class="font-semibold cursor-pointer">归档密钥托管与销毁</summary>
      <p v-if="custody.isError.value" role="alert">暂时无法核对托管状态。</p>
      <template v-else-if="archive">
        <p class="mt-3">新密钥托管 · {{ !archive.configured ? '未接入' : archive.transit ? 'Vault Transit' : '本机主密钥' }} · {{ archive.protected_transport ? '服务地址启用 HTTPS' : '未全程使用 HTTPS' }}</p>
        <p>有效日密钥 · 独立托管 {{archive.external_keys}} · 本机 {{archive.local_keys}} · 已销毁 {{archive.destroyed}} · 已清理对象组 {{archive.purged}}</p>
        <p class="text-muted-foreground">按主体和 UTC 日计数。托管方式只表示配置，归档成功以有效密钥与调用记录为准。冻结中的内容不参与过期清理。</p>
      </template>
    </details>
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">内容调阅</h1>
        <p class="text-sm text-muted-foreground">只有开启了内容留存的部门可以调阅；每次查看都记入审计日志。</p>
      </div>
      <ActionDialog
        v-if="can('content:request_access')"
        label="申请调阅"
        variant="solid"
        description="提交后需另一位有审批权限的同事批准。"
        :ready="form.department_id !== '' && form.call_id.trim() !== '' && form.day !== ''"
        :action="request"
        @open="form.call_id = ''; form.allow_export = false"
      >
        <label class="flex flex-col gap-1 text-sm">部门<SSelect v-model="form.department_id" :items="deptItems" placeholder="开启了留存的部门" /></label>
        <label class="flex flex-col gap-1 text-sm">调用 ID<SInput v-model="form.call_id" /></label>
        <label class="flex flex-col gap-1 text-sm">调用日期<input v-model="form.day" type="date" class="h-9 rounded border bg-card px-2" /></label>
        <label class="flex flex-col gap-1 text-sm">
          用途
          <SSelect v-model="form.purpose" :items="Object.entries(PURPOSES).map(([value, label]) => ({ value, label }))" />
        </label>
        <SCheckbox v-model="form.allow_export" label="同时申请加密取证导出（仅限本次调用）" />
      </ActionDialog>
    </div>
    <SAlert v-if="approvals.isError.value" color="destructive" :description="errorText(approvals.error.value)" />
    <SAlert v-if="readError" color="destructive" :description="readError" />
    <h2 class="text-sm font-medium">我的调阅申请</h2>
    <STable :columns="columns" :data="mine" :row-key="(row: Approval) => row.id" :multiple="false">
      <template #payload="{ row }">
        <div class="flex flex-col text-xs">
          <code>{{ target(row).call_id }}</code>
          <span class="text-muted-foreground">{{ target(row).day }} · {{ PURPOSES[(row.payload as Record<string, Purpose>).purpose] ?? '' }}</span>
        </div>
      </template>
      <template #reason="{ value }"><span class="line-clamp-2 text-sm">{{ value }}</span></template>
      <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #status="{ value }">
        <STag size="sm" variant="soft" :color="statusColor(String(value))" :content="staffStatus(String(value))" />
      </template>
      <template #id="{ row }">
        <SButton v-if="(row.status === 'approved' || row.status === 'applied') && row.payload.allow_export === true" size="sm" :loading="exporting" @click="exportPackage(row.id)">导出加密取证包</SButton>
        <SButton v-if="row.status === 'approved' || row.status === 'applied'" size="sm" variant="ghost" @click="read(row)">查看内容</SButton>
      </template>
    </STable>
    <SEmpty v-if="approvals.data.value && mine.length === 0" title="还没有调阅申请" />

    <SDialog title="取证包已校验" :open="!!receipt" @update:open="receipt=null">
      <div v-if="receipt" class="grid gap-3 text-sm">
        <p>请用支持 AES-256 的解压工具打开 ZIP，按 manifest.json 校验正文摘要。请将解压口令与文件分开保存。关闭后不再显示口令。</p>
        <strong>一次性展示的解压口令</strong><code class="select-all break-all">{{ receipt.password }}</code>
        <p class="break-all">文件 SHA-256　{{ receipt.sha256 }}</p>
        <SButton @click="receipt=null">口令已单独保存</SButton>
      </div>
    </SDialog>
    <SDrawer
      :open="content !== null"
      side="right"
      class="w-full sm:max-w-3xl"
      title="调用内容"
      description="内容已解密展示，请勿外传。本次查看已记入审计日志。"
      :show-fullscreen="false"
      :show-confirm="false"
      @update:open="(v: boolean) => { if (!v) content = null }"
    >
      <FieldReview v-if="content" :value="content.value" />
    </SDrawer>
  </section>
</template>
