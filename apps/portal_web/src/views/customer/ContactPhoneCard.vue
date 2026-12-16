<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { useMutation, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatTime } from '../../format'

// 联系手机：出账、逾期停用、违规冻结等通知短信发到这里（白牌交付，短信经 gw_sms 发送）
const queryClient = useQueryClient()
const { org, orgId, isAdmin } = useOrg()

const phone = ref('')
const code = ref('')
const cooldown = ref(0)
let timer: ReturnType<typeof setInterval> | undefined

function startCooldown() {
  cooldown.value = 60
  clearInterval(timer)
  timer = setInterval(() => {
    cooldown.value -= 1
    if (cooldown.value <= 0) clearInterval(timer)
  }, 1000)
}
onBeforeUnmount(() => clearInterval(timer))

const sendCode = useMutation({
  mutationFn: () =>
    unwrap(
      api.POST('/api/v1/customer-orgs/{org_id}/contact-phone/code', {
        params: { path: { org_id: orgId.value as string } },
        body: { phone: phone.value.trim() }
      })
    ),
  onSuccess: startCooldown
})

const verify = useMutation({
  mutationFn: () =>
    unwrap(
      api.PUT('/api/v1/customer-orgs/{org_id}/contact-phone', {
        params: { path: { org_id: orgId.value as string } },
        body: { phone: phone.value.trim(), code: code.value.trim() }
      })
    ),
  onSuccess: () => {
    code.value = ''
    phone.value = ''
    sendCode.reset()
    void queryClient.invalidateQueries({ queryKey: ['org'] })
  }
})

const current = computed(() => org.data.value?.contact_phone_masked ?? null)
const error = computed(() =>
  sendCode.isError.value ? errorText(sendCode.error.value) : verify.isError.value ? errorText(verify.error.value) : ''
)
</script>

<template>
  <SCard title="联系手机" description="账单出账、逾期停用、违规冻结等通知会以短信发到这个号码。">
    <p class="text-sm">
      <template v-if="current">
        {{ current }}
        <span class="text-muted-foreground">（{{ formatTime(org.data.value?.contact_phone_verified_at ?? '') }} 验证）</span>
      </template>
      <span v-else class="text-muted-foreground">未设置，收不到通知短信。</span>
    </p>
    <form v-if="isAdmin" class="mt-3 flex flex-wrap items-end gap-2" @submit.prevent="verify.mutate()">
      <label class="flex flex-col gap-1 text-sm">
        手机号
        <SInput v-model="phone" :maxlength="20" inputmode="tel" autocomplete="tel" />
      </label>
      <SButton
        type="button"
        variant="outline"
        :disabled="!phone.trim() || cooldown > 0 || sendCode.isPending.value"
        @click="sendCode.mutate()"
      >
        {{ cooldown > 0 ? `${cooldown} 秒后重发` : '发送验证码' }}
      </SButton>
      <label class="flex flex-col gap-1 text-sm">
        验证码
        <SInput v-model="code" :maxlength="8" inputmode="numeric" autocomplete="one-time-code" />
      </label>
      <SButton type="submit" :disabled="!sendCode.isSuccess.value || !code.trim() || verify.isPending.value">
        {{ current ? '更换' : '验证并保存' }}
      </SButton>
    </form>
    <SAlert v-if="error" class="mt-2" color="destructive" :description="error" />
  </SCard>
</template>
