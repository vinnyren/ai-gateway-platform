<script setup lang="ts">
import { computed } from 'vue'
import { reviewFields } from './fieldReview'
const props=defineProps<{value:unknown;label?:string}>()
const rows=computed(()=>reviewFields(props.value))
</script>
<template>
  <div role="group" :aria-label="label||'字段明细'" class="review">
    <strong v-if="label">{{ label }}</strong>
    <dl>
      <div v-for="(row,i) in rows" :key="i">
        <dt :title="row.key">{{ row.path }}</dt>
        <dd>{{ row.text }}</dd>
      </div>
    </dl>
  </div>
</template>
<style scoped>
.review {min-width:0;font-size:13px;line-height:1.55}
dl {max-height:25rem;overflow:auto;margin-block:6px;border:1px solid hsl(var(--border));border-radius:8px;container-type:inline-size}
dl>div {display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);padding:8px 12px;gap:4px 12px;overflow-wrap:anywhere}
dl>div+div {border-top:1px solid hsl(var(--border))}
dt {color:hsl(var(--muted-foreground))}
dd {font-variant-numeric:tabular-nums;white-space:pre-wrap}
@container(max-width:360px){dl>div{grid-template-columns:1fr}}
</style>
