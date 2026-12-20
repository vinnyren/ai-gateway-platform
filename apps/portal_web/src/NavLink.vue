<script setup lang="ts">
import { Icon } from '@iconify/vue'
import { RouterLink } from 'vue-router'

defineProps<{ to: string; label: string }>()
const icons: Record<string, string> = {
  'runtime?lab=1': 'lucide:terminal',
  gateway: 'lucide:waypoints',
  'key-policies': 'lucide:key-round',
  intelligence: 'lucide:radar',
  lens: 'lucide:scan-search',
  'lens-insights': 'lucide:chart-pie',
  routing: 'lucide:route',
  'customer-management': 'lucide:users',
  downstream: 'lucide:contact-round',
  integrations: 'lucide:network',
  governance: 'lucide:file-check-2',
  insights: 'lucide:chart-no-axes-combined',
  overview: 'lucide:layout-dashboard',
  tokens: 'lucide:key-round',
  models: 'lucide:boxes',
  usage: 'lucide:chart-no-axes-combined',
  notifications: 'lucide:bell',
  members: 'lucide:users',
  billing: 'lucide:wallet',
  kyc: 'lucide:badge-check',
  approvals: 'lucide:list-checks',
  runtime: 'lucide:activity',
  'customer-orgs': 'lucide:building-2',
  compliance: 'lucide:file-check-2',
  'price-books': 'lucide:book-open',
  catalog: 'lucide:boxes',
  plans: 'lucide:package',
  payments: 'lucide:credit-card',
  refunds: 'lucide:receipt-text',
  redeem: 'lucide:ticket',
  statements: 'lucide:files',
  moderation: 'lucide:shield-check',
  channels: 'lucide:network',
  sms: 'lucide:message-square',
  accounts: 'lucide:user-circle',
  roles: 'lucide:user-cog',
  audit: 'lucide:scroll-text',
  departments: 'lucide:folders',
  employees: 'lucide:users',
  'cost-report': 'lucide:chart-column',
  'content-access': 'lucide:file-lock'
}
</script>

<template>
  <RouterLink :to="to" class="section-link" :exact-active-class="to.includes('?lab=1') !== ($route.query.lab==='1') ? '' : undefined">
    <Icon :icon="icons[to.split('/').at(-1) ?? ''] ?? 'lucide:circle'" />
    {{ label }}<slot />
  </RouterLink>
</template>
