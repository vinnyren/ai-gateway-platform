<script setup lang="ts">
import { computed, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatTime } from '../../format'

type SubjectType = Schemas['KycSubmitIn']['subject_type']

const queryClient = useQueryClient()
const { orgId, isAdmin } = useOrg()

const kyc = useQuery({
  queryKey: ['kyc', orgId],
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/customer-orgs/{org_id}/kyc', {
        params: { path: { org_id: orgId.value as string } }
      })
    ),
  enabled: computed(() => orgId.value !== null)
})

const STATUS: Record<string, { color: 'info' | 'success' | 'warning' | 'destructive'; title: string; text: string }> = {
  none: { color: 'info', title: '未实名', text: '预付费组织须完成实名认证，平台才能为你开户。' },
  pending: { color: 'info', title: '审核中', text: '资料已提交，平台合规人员审核后会更新结果，通常在 1 个工作日内。' },
  verified: { color: 'success', title: '已实名', text: '实名认证已通过。' },
  rejected: { color: 'warning', title: '未通过', text: '上次提交未通过，请核对后重新提交。' }
}

const TYPES = [
  { label: '个人', value: 'individual' },
  { label: '企业', value: 'enterprise' }
]

const subjectType = ref<SubjectType>('individual')
const name = ref('')
const idNumber = ref('')
const legalRep = ref('')
const isEnterprise = computed(() => subjectType.value === 'enterprise')
const canSubmit = computed(
  () => kyc.data.value?.accepting && (kyc.data.value.kyc_status === 'none' || kyc.data.value.kyc_status === 'rejected')
)

const submit = useMutation({
  mutationFn: () =>
    unwrap(
      api.POST('/api/v1/customer-orgs/{org_id}/kyc', {
        params: { path: { org_id: orgId.value as string } },
        body: {
          subject_type: subjectType.value,
          name: name.value.trim(),
          id_number: idNumber.value.trim(),
          legal_rep_name: isEnterprise.value ? legalRep.value.trim() : null
        }
      })
    ),
  onSuccess: () => {
    // 证件号只在提交时经过浏览器，提交后立即清空
    idNumber.value = ''
    void queryClient.invalidateQueries({ queryKey: ['kyc'] })
    void queryClient.invalidateQueries({ queryKey: ['org'] })
  }
})

const status = computed(() => STATUS[kyc.data.value?.kyc_status ?? 'none'])
const latest = computed(() => kyc.data.value?.latest ?? null)
</script>

<template>
  <section class="flex flex-col gap-4">
    <h1 class="text-xl font-semibold">实名认证</h1>

    <div v-if="kyc.isPending.value" class="flex justify-center py-8"><SSpinner /></div>
    <SAlert v-else-if="kyc.isError.value" color="destructive" :description="errorText(kyc.error.value)" />

    <template v-else-if="kyc.data.value">
      <SAlert :color="status.color" :title="status.title" :description="status.text" />

      <SCard v-if="latest" title="最近一次提交">
        <dl class="grid grid-cols-[8rem_1fr] gap-y-2 text-sm">
          <dt class="text-muted-foreground">主体</dt>
          <dd>{{ latest.subject_type === 'enterprise' ? '企业' : '个人' }} · {{ latest.subject_name }}</dd>
          <template v-if="latest.legal_rep_name">
            <dt class="text-muted-foreground">法定代表人</dt>
            <dd>{{ latest.legal_rep_name }}</dd>
          </template>
          <dt class="text-muted-foreground">证件号</dt>
          <dd class="tabular-nums">{{ latest.id_masked }}</dd>
          <dt class="text-muted-foreground">提交时间</dt>
          <dd>{{ formatTime(latest.created_at) }}</dd>
          <template v-if="latest.reason">
            <dt class="text-muted-foreground">原因</dt>
            <dd>{{ latest.reason }}</dd>
          </template>
        </dl>
      </SCard>

      <SAlert
        v-if="!kyc.data.value.accepting"
        color="warning"
        description="平台暂未开放实名认证，请联系平台运营。"
      />
      <SAlert v-else-if="canSubmit && !isAdmin" color="info" description="请联系组织管理员完成实名认证。" />

      <SCard
        v-else-if="canSubmit"
        title="提交实名资料"
        description="信息须与证件一致。证件号加密保存，仅在监管调取或人工审核时由合规人员查看，每次查看都有记录。"
      >
        <form class="flex max-w-md flex-col gap-3" @submit.prevent="submit.mutate()">
          <label class="flex flex-col gap-1 text-sm">
            主体类型
            <SSelect v-model="subjectType" :items="TYPES" aria-label="主体类型" />
          </label>
          <label class="flex flex-col gap-1 text-sm">
            {{ isEnterprise ? '企业名称（与营业执照一致）' : '姓名' }}
            <SInput v-model="name" required :maxlength="100" autocomplete="off" />
          </label>
          <label class="flex flex-col gap-1 text-sm">
            {{ isEnterprise ? '统一社会信用代码' : '身份证号' }}
            <SInput v-model="idNumber" required :maxlength="40" autocomplete="off" spellcheck="false" />
          </label>
          <label v-if="isEnterprise" class="flex flex-col gap-1 text-sm">
            法定代表人姓名
            <SInput v-model="legalRep" required :maxlength="50" autocomplete="off" />
          </label>
          <SAlert v-if="submit.isError.value" color="destructive" :description="errorText(submit.error.value)" />
          <SButton
            type="submit"
            :loading="submit.isPending.value"
            :disabled="!name.trim() || !idNumber.trim() || (isEnterprise && !legalRep.trim())"
          >
            提交
          </SButton>
        </form>
      </SCard>
    </template>
  </section>
</template>
