<script setup lang="ts">
import { computed,ref } from 'vue'
import { pageGuides } from './pageGuides'
const props=defineProps<{path:string}>()
const open=ref(false)
const guide=computed(()=>pageGuides[props.path.replace(/^\/admin\//,'')])
</script>
<template>
  <details v-if="guide" class="help" @toggle="open=($event.target as HTMLDetailsElement).open">
    <summary>操作说明</summary>
    <div v-if="open">
      <section><strong>如何操作</strong><p>{{guide[0]}}</p></section>
      <section><strong>影响与核对</strong><p>{{guide[1]}}</p></section>
    </div>
  </details>
</template>
<style scoped>
.help{font-size:13px; margin-bottom:14px;color:hsl(var(--muted-foreground))}
summary{width:max-content;display:flex;align-items:center;gap:7px;cursor:pointer;color:hsl(var(--primary));font-weight:550}
summary::before{content:'?';font:600 11px/15px system-ui;width:17px;height:17px;text-align:center;border-radius:50%;border:1px solid currentColor}
summary::after{content:'';width:6px;height:6px;border:solid currentColor;border-width:0 1.5px 1.5px 0;transform:rotate(45deg);margin:-3px 0 0 2px}
details[open] summary::after{transform:rotate(225deg);margin-top:2px}
div{background:hsl(var(--card,0 0% 100%));border:1px solid hsl(var(--border));border-radius:9px;display:grid;grid-template-columns:1fr 1fr;padding:14px 18px;gap:24px;margin-top:10px;line-height:1.7}
strong{color:var(--ink);font-weight:600}
p{margin-top:4px}
@media(max-width:760px){div{grid-template-columns:auto;gap:10px}}
</style>
