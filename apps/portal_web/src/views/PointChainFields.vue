<script lang="ts">
export const fallbacks = {
  block: '拦截新请求',
  points: '赠点 → 付费点点 → 拦截',
  points_cash: '赠点 → 付费点点 → 不足整笔转现金',
  cash: '整笔转现金'
}
</script>
<script setup lang="ts">
const limits=defineModel<{
  concurrency:number;rpm:number;addon_first:boolean;fallback:keyof typeof fallbacks
}>({required:true})
</script>
<template>
  <fieldset class="policy-fields">
    <label>并发上限<input v-model.number="limits.concurrency" type="number" min="0" max="100000" required /></label>
    <label>每分钟请求上限<input v-model.number="limits.rpm" type="number" min="0" max="1000000" required /></label>
    <label>优先扣减<select v-model="limits.addon_first">
      <option :value="false">套餐 → 加量包</option><option :value="true">加量包 → 套餐</option>
    </select></label>
    <label>两项额度都不足时<select v-model="limits.fallback">
      <option v-for="(title,key) in fallbacks" :key="key" :value="key">{{ title }}</option>
    </select></label>
    <p>填 0 表示本层不限。组织与套餐同时生效时取较低上限，只有双方都允许才会转现金。赠点按到期时间从早到晚扣减。</p>
  </fieldset>
</template>
<style scoped>
.policy-fields {display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(180px,100%),1fr));min-width:0;grid-column:1/-1;font-size:14px}
input,select {display:block;width:100%;margin-top:4px;padding:7px;border:1px solid hsl(var(--input));border-radius:6px;background:hsl(var(--background))}
p {grid-column:1/-1;color:hsl(var(--muted-foreground));font-size:13px}
</style>
