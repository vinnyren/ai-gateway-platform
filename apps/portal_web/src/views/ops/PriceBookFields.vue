<script setup lang="ts">
import { blankPrice, type Draft } from './priceForm'
import {computed} from 'vue'
import {usePlans} from './personal/usePlans'
import PriceRuleFields from './PriceRuleFields.vue'
import PointPolicyEditor from './PointPolicyEditor.vue'

const d = defineModel<Draft>({required:true})
const {config}=usePlans()
const missing=computed(()=>Object.entries(config.value?.channels??{}).filter(([,c])=>!d.value.channels.some(x=>x.name===c.name)))
function addCosts(){
 for (const [alias,c] of missing.value) d.value.channels.push({name:c.name,model:'exp/'+alias,added:true,cost:blankPrice()})
}
function scaled(event:Event){
  return Math.round((event.target as HTMLInputElement).valueAsNumber * 1e6)
}
function copyModel(i:number) {
  const spec=JSON.parse(JSON.stringify(d.value.models[i]))
  d.value.models.push({...spec,name:'',added:true})
}
</script>

<template>
  <div class="editor">
    <PointPolicyEditor v-model="d" />
    <details>
      <summary>价格等级（{{ d.levels.length }}）与外币汇率（{{ d.fx.length }}）</summary>
      <p>标准等级 standard 必须保留。客户售价按外币汇率、模型倍率、等级倍率相乘。倍率 1 表示原价，0.9 表示九折。</p>
      <div v-for="(item,i) in d.levels" :key="i" class="fields">
        <label>等级名称<input v-model.trim="item.name" :readonly="item.name==='standard'" required /></label>
        <label>等级倍率<input type="number" min="0.000001" step="0.000001" :value="item.value/1e6" required @input="item.value=scaled($event)" /></label>
        <SButton v-if="item.name!=='standard'" type="button" size="sm" variant="ghost" @click="d.levels.splice(i,1)">移除等级</SButton>
      </div>
      <SButton type="button" size="sm" variant="outline" @click="d.levels.push({name:'',value:1e6})">添加价格等级</SButton>
      <p>人民币为结算货币。每种外币填写 1 单位可兑换的人民币金额，例如 USD 对应 7.1。</p>
      <div v-for="(item,i) in d.fx" :key="i" class="fields">
        <label>外币代码<input v-model.trim="item.name" required pattern="[A-Z]{3}" maxlength="3" /></label>
        <label>折合人民币（元）<input type="number" min="0.000001" step="0.000001" :value="item.value/1e6" required @input="item.value=scaled($event)" /></label>
        <SButton type="button" size="sm" variant="ghost" @click="d.fx.splice(i,1)">移除汇率</SButton>
      </div>
      <SButton type="button" size="sm" variant="outline" @click="d.fx.push({name:'',value:1e6})">添加外币汇率</SButton>
    </details>
    <details>
      <summary>模型基准成本与售价倍率（{{ d.models.length }}）</summary>
      <p>每个对外模型配置一条成本价。复制可沿用已有单价与阶梯，再修改模型标识。移除模型会使新版本停止报价。</p>
      <details v-for="(item,i) in d.models" :key="i" :open="item.added">
        <summary>{{ item.name || '新模型' }} · {{ item.base_cost.currency }} × {{ item.ratio_ppm/1e6 }}</summary>
        <div class="fields">
          <label>模型标识<input v-model="item.name" required placeholder="网关使用的模型别名" /></label>
          <label>模型倍率<input type="number" min="0.000001" step="0.000001" :value="item.ratio_ppm/1e6" required @input="item.ratio_ppm=scaled($event)" /></label>
        </div>
        <PriceRuleFields v-model="item.base_cost" />
        <SButton type="button" size="sm" variant="outline" @click="copyModel(i)">复制模型定价</SButton>
        <SButton type="button" size="sm" variant="ghost" @click="d.models.splice(i,1)">移除模型</SButton>
      </details>
      <SButton type="button" size="sm" variant="outline" @click="d.models.push({added:true,name:'',ratio_ppm:1e6,base_cost:blankPrice()})">添加模型定价</SButton>
    </details>
    <details>
      <summary>渠道采购成本（{{ d.channels.length }}）</summary>
      <SButton v-if="missing.length" type="button" size="sm" variant="outline" @click="addCosts">导入未定价的内部渠道（{{missing.length}}）</SButton>
      <p>按实际使用的渠道核算上游成本。这里的单价不改变客户的现金售价。</p>
      <datalist id="published-models"><option v-for="m in d.models" :key="m.name" :value="m.name" /></datalist>
      <details v-for="(item,i) in d.channels" :key="i" :open="item.added">
        <summary>{{ item.name || '新渠道' }} · {{ item.model }}</summary>
        <div class="fields">
          <label>渠道标识<input v-model="item.name" required /></label>
          <label>对应模型<input v-model="item.model" list="published-models" required /></label>

        </div>
        <PriceRuleFields v-model="item.cost" />
        <SButton type="button" size="sm" variant="ghost" @click="d.channels.splice(i,1)">移除渠道</SButton>
      </details>
      <SButton type="button" size="sm" variant="outline" @click="d.channels.push({added:true,name:'',model:'',cost:blankPrice()})">添加采购成本</SButton>
    </details>
    <details>
      <summary>客户专属价（{{ d.exclusive.length }}）</summary>
      <p>专属价仅对指定客户和模型生效，按人民币直接报价，优先于模型和等级倍率。</p>
      <div v-for="(item,i) in d.exclusive" :key="i">
        <div class="fields">
          <label>客户组织标识<input v-model.trim="item.org" required placeholder="客户组织 ID" /></label>
          <label>专属模型<select v-model="item.model" required>
            <option v-for="m in d.models" :key="m.name" :value="m.name">{{ m.name }}</option>
          </select></label>
        </div>
        <PriceRuleFields v-model="item.price" cny-only />
        <SButton type="button" size="sm" variant="ghost" @click="d.exclusive.splice(i,1)">移除专属价</SButton>
      </div>
      <SButton type="button" size="sm" variant="outline" @click="d.exclusive.push({org:'',model:'',price:blankPrice()})">添加专属价</SButton>
    </details>
  </div>
</template>
<style scoped>
.editor {font-size:13px;display:grid;gap:14px;min-width:0}
.fields {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(130px,100%),1fr));gap:10px;margin:10px 0;align-items:end}
summary {cursor:pointer;font-weight:600;padding:8px 0;overflow-wrap:anywhere}
details {border-top:1px solid hsl(var(--border))}
details details {margin:6px 0;padding:6px 12px;background:hsl(var(--muted));border-radius:6px;border:0}
p {margin:6px 0;color:hsl(var(--muted-foreground))}
input,select {display:block;width:100%;border:1px solid hsl(var(--input));background:hsl(var(--background));padding:7px;border-radius:6px;margin-top:4px}
</style>
