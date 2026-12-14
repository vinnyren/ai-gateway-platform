<script setup lang="ts">
import MarketplacePage from '../MarketplacePage.vue'
import { useOrg } from '../../composables/org'

const { orgId } = useOrg()
</script>

<template>
  <MarketplacePage v-if="orgId" :org-id="orgId" />
</template>
