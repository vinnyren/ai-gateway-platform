import type { Schemas } from '../../api/client'

export type TokenRates = {
  input: number
  output: number
  cache_read?: number | null
  cache_write?: number | null
  reasoning?: number | null
}
export type Price = TokenRates & {
  currency: string
  per_request?: number
  tiers?: (TokenRates & { when_input_tokens_gt: number })[]
}
export type Book = {
  tiers: Record<string,number>
  fx_rates?: Record<string,number>
  models?: Record<string,{base_cost:Price;ratio_ppm:number}>
  channels?: Record<string,{model:string;cost:Price}>
  exclusive?: Record<string,Record<string,Price>>
  points?: Partial<Schemas['PointPolicy']>
  billing?: { rounding?:string; failure?:string }
}

export function blankPrice(): Price { return {currency:'CNY',input:0,output:0,tiers:[]} }

export function fromBook(value: unknown) {
  const book = JSON.parse(JSON.stringify(value ?? {tiers:{standard:1000000}})) as Book
  return {
    points: book.points, billing: book.billing,
    levels: Object.entries(book.tiers).map(([name,value]) => ({name, value})),
    fx: Object.entries(book.fx_rates ?? {}).map(([name,value]) => ({name, value})),
    models: Object.entries(book.models ?? {}).map(([name,spec]) => ({name,...spec,added:false})),
    channels: Object.entries(book.channels ?? {}).map(([name,spec]) => ({name,...spec,added:false})),
    exclusive: Object.entries(book.exclusive ?? {}).flatMap(([org,items]) =>
      Object.entries(items).map(([model,price]) => ({org,model,price})))
  }
}
export type Draft = ReturnType<typeof fromBook>
export function toBook(d: Draft): Book {
  const mapValues = (rows: Draft['fx']) => Object.fromEntries(rows.map(r => [r.name,r.value]))
  const exclusive = Object.fromEntries(Array.from(new Set(d.exclusive.map(e => e.org)), org =>
    [org, Object.fromEntries(d.exclusive.filter(e => e.org===org).map(e => [e.model,e.price]))]))
  return {
    tiers:mapValues(d.levels), fx_rates:mapValues(d.fx),
    models:Object.fromEntries(d.models.map(({name,added:_,...spec}) => [name,spec])),
    channels:Object.fromEntries(d.channels.map(({name,added:_,...spec}) => [name,spec])),
    exclusive, points:d.points, billing:d.billing
  }
}
export function unique(names: string[]) {
  return names.every(s => s.trim() && s === s.trim()) && names.length===new Set(names).size
}
const positive = (value:number) => Number.isSafeInteger(value) && value > 0
function validPrices(p: TokenRates) {
  return [p.input,p.output,p.cache_read ?? 0,p.cache_write ?? 0,p.reasoning ?? 0].every(n => Number.isSafeInteger(n) && n >= 0)
}
export function validPrice(p: Price) {
  return /^[A-Z]{3}$/.test(p.currency) && validPrices(p) && Number.isSafeInteger(p.per_request ?? 0) &&
    (p.per_request ?? 0)>=0 && (p.tiers ?? []).every((t,i,tiers) =>
      validPrices(t) && Number.isSafeInteger(t.when_input_tokens_gt) &&
      t.when_input_tokens_gt > (i ? tiers[i-1].when_input_tokens_gt : -1))
}
export function problem(d: Draft) {
  for (const group of [d.fx,d.levels,d.models,d.channels]) {
    if (!unique(group.map(r=>r.name))) return '请补全名称并检查是否重复。名称前后不能有空格。'
  }
  if (!d.levels.some(l => l.name==='standard') || d.levels.some(l => !positive(l.value))) return '请保留 standard 并为每个价格等级设置正倍率。'
  if (d.fx.some(c => !/^[A-Z]{3}$/.test(c.name) || c.name==='CNY' || !positive(c.value))) return '外币应使用三个大写字母，汇率必须大于零。人民币无需配置汇率。'
  const currencies=['CNY',...d.fx.map(r=>r.name)]
  if (d.models.some(m=>!positive(m.ratio_ppm))) return '模型倍率必须大于零。'
  const models=d.models.map(m=>m.name)
  if (d.channels.some(c=>!c.model.trim())) return '请选择渠道对应的模型。'
  if (d.exclusive.some(e=>!e.org.trim() || !models.includes(e.model) || e.price.currency!=='CNY')
    || !unique(d.exclusive.map(e=>JSON.stringify([e.org,e.model])))) return '专属价请填写客户组织和已定价模型，同一客户的同一模型只保留一条人民币报价。'
  const prices=[...d.models.map(m=>m.base_cost),...d.channels.map(c=>c.cost),...d.exclusive.map(e=>e.price)]
  if (prices.some(p=>!currencies.includes(p.currency))) return '请先为所用外币配置汇率。'
  if (prices.some(p=>!validPrice(p))) return '单价不可为负，输入阶梯门槛须为递增整数。'
  const p=d.points
  const factor=(p?.contract_ppm ?? 1e6)*(p?.period_ppm ?? 1e6)*(p?.group_ppm ?? 1e6)/1e18
  if (factor<0.1 || factor>10 || !positive(p?.points_per_yuan ?? 100)) return '请检查每元点数与默认倍率。'
  if (p?.rules?.some(r=>!positive(r.ppm) || r.ppm>1e7 || (r.maximum!=null && r.maximum<=(r.minimum??0)) || (r.start??0)===(r.end??24))) return '请检查条件倍率、起止时段与用量区间。'
  return ''
}
