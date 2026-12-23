import { computed, type Ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, unwrap } from './api/client'
import { topics } from './featureGuide'
import { useStaff } from './staff/perms'

type Result = { label:string; kind:string; path:string; query:Record<string,string> }
function fuzzy(value:string,needle:string) {
  let at=0
  const haystack=value.toLowerCase()
  for(const char of needle.toLowerCase().replace(/\s+/g,'')){
    const found=haystack.indexOf(char,at)
    if(found<0) return false
    at=found+1
  }
  return true
}
export function useCommands(search:Ref<string>,paths:Ref<Set<string>>,org:Ref<string|null>) {
  const {can}=useStaff()
  const available=(path:string)=>computed(()=>paths.value.has(path) && search.value.length>=2)
  const catalog=useQuery({
    queryKey:['product-desk'],
    enabled:available('/admin/catalog'),
    queryFn:()=>unwrap(api.GET('/api/v1/catalog/products'))
  })
  const gateway=useQuery({
    queryKey:['key-index','',0],
    enabled:available('/admin/key-policies'),
    queryFn:()=>unwrap(api.GET('/api/v1/gateway/keys',{params:{query:{offset:0,q:''}}}))
  })
  const tokensAvailable=available('/admin/my/tokens')
  const customer=useQuery({
    queryKey:['tokens',org],
    enabled:computed(()=>!!org.value && tokensAvailable.value),
    queryFn:()=>unwrap(api.GET('/api/v1/customer-orgs/{org_id}/tokens',{params:{path:{org_id:org.value!}}}))
  })
  return computed(()=>{
    const word=search.value
    const result:Result[]=[]
    if(!word) return result
    function add(path:string,kind:string,label:string,query:Record<string,string>) {
      if(paths.value.has(path) && fuzzy(label,word))result.push({kind,label,path,query})
    }
    if(word.length>=2){
      for(const row of catalog.data.value?.lines??[])add('/admin/catalog','模型',row.model,{model:row.model})
      for(const key of gateway.data.value?.tokens??[])add('/admin/key-policies','令牌',key.title,{token:key.id})
      for(const key of customer.data.value??[])add('/admin/my/tokens','令牌',key.alias,{token:key.id})
    }
    for(const [id,name,,page,scope] of topics){
      if(scope!=='隔离'||can('channel:manage_experiment'))add('/admin/'+page,'说明',id+' '+name,{topic:id})
    }
    return result.slice(0,10)
  })
}
