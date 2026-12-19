<script setup lang="ts">
import type { Price, TokenRates } from './priceForm'

const price = defineModel<Price>({required:true})
defineProps<{ cnyOnly?:boolean }>()
const fields = [
  ['input','输入单价'],['output','输出单价'],['cache_read','缓存读取'],
  ['cache_write','缓存写入'],['reasoning','推理单价']
] as const
function setPrice(r:TokenRates,key:keyof TokenRates,event:Event){
  const input=event.target as HTMLInputElement
  if (!input.value && key!=='input' && key!=='output') { r[key]=null; return }
  r[key]=Math.round(input.valueAsNumber*1e6)
}
function addTier() {
  const tiers=price.value.tiers ??= []
  const last=tiers.at(-1) ?? price.value
  const {input,output,cache_read,cache_write,reasoning}=last
  tiers.push({input,output,cache_read,cache_write,reasoning,when_input_tokens_gt:(tiers.at(-1)?.when_input_tokens_gt ?? 0)+100000})
}
</script>

<template>
  <div class="rates">
    <p>填写每百万 token 的原币单价，最多 6 位小数。缓存读写留空沿用输入单价，推理留空沿用输出单价。按次费用另计。</p>
    <div class="controls">
      <label>计价币种<input v-model.trim="price.currency" :readonly="cnyOnly" maxlength="3" pattern="[A-Z]{3}" required placeholder="CNY" /></label>
      <label>按次费用<input type="number" min="0" step="0.000001" :value="(price.per_request ?? 0)/1e6"
        @input="price.per_request = Math.round(Number(($event.target as HTMLInputElement).value)*1e6)" /></label>
      <label v-for="[key,label] in fields" :key="key">{{ label }}
        <input type="number" min="0" step="0.000001" :value="price[key]==null?'':price[key]!/1e6"
          :required="key==='input'||key==='output'" placeholder="沿用" @input="setPrice(price,key,$event)" />
      </label>
    </div>
    <div v-for="(tier,i) in price.tiers" :key="i" class="controls tier">
      <label>输入量超过（token）<input v-model.number="tier.when_input_tokens_gt" type="number" min="0" required /></label>
      <label v-for="[key,label] in fields" :key="key">{{ label }}
        <input type="number" min="0" step="0.000001" :value="tier[key]==null?'':tier[key]!/1e6"
          :required="key==='input'||key==='output'" placeholder="沿用" @input="setPrice(tier,key,$event)" />
      </label>
      <SButton type="button" size="sm" variant="ghost" @click="price.tiers?.splice(i,1)">移除阶梯</SButton>
    </div>
    <SButton type="button" size="sm" variant="outline" @click="addTier">增加输入阶梯</SButton>
    <p>按含缓存的输入总量匹配最高门槛。超过门槛后，整笔调用使用该档单价。</p>
  </div>
</template>
<style scoped>
.rates {display:grid;gap:8px;font-size:13px}
.controls {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(128px,100%),1fr));gap:8px;align-items:end}
input {display:block;width:100%;padding:6px 8px;border-radius:6px;border:1px solid hsl(var(--input));background:hsl(var(--background));margin-top:4px}
p {color:hsl(var(--muted-foreground))}
.tier {border-top:1px solid hsl(var(--border));padding-top:8px}
</style>
