const labels = new Map(Object.entries({
  authorization:'授权依据编号', percent:'正文比例（%）', days:'授权天数', sample_until:'到期恢复全量',
  org_id:'组织', organization:'组织', team_id:'团队', project_id:'项目', customer_id:'客户', username:'用户名', subject:'用户标识',
  department_id:'部门', account_id:'账户', user_id:'用户', group:'分组', role:'角色', roles:'角色', permissions:'权限',
  amount_micros:'金额（微元）', delta_micros:'变动（微元）', budget_micros:'预算（微元）', limit_micros:'额度（微元）',
  model:'模型', models:'模型列表', channels:'渠道列表', channel_id:'渠道', endpoint:'接口', provider:'供应商', tiers:'价格等级或阶梯',
  base_cost:'基准成本', currency:'币种', ratio_ppm:'售价倍率（百万分比）', fx_rates:'汇率', exclusive:'客户专属价', cost:'采购价',
  input:'输入', output:'输出', per_request:'每次请求', cache_read:'缓存读取', cache_write:'缓存写入', reasoning:'推理',
  when_input_tokens_gt:'输入超过（Token）', points:'点数', billing:'计费规则', rounding:'舍入方式', failure:'失败处理',
  name:'名称', code:'编码', enabled:'启用', active:'生效', status:'状态', version:'版本', reason:'原因', description:'说明',
  request_id:'请求编号', token_id:'令牌', created_at:'创建时间', expires_at:'到期时间', effective_at:'生效时间', updated_at:'更新时间',
  rpm:'每分钟请求数', tpm:'每分钟 Token 数', weight:'权重', priority:'优先级', strategy:'策略', rules:'规则', config:'设置',
  type:'类型', mode:'模式', scope:'范围', policy:'策略', value:'数值', content:'内容', payload:'申请资料', messages:'消息',
  release:'生效安排', base:'全量基线版本', orgs:'灰度客户组织', starts:'生效时间', ends:'自动回退时间', points_per_yuan:'每元点数',
  prompt:'提示词', response:'响应', request:'请求', actions:'操作', action:'操作', plan_code:'套餐编号', period:'周期', limit:'限额',
  published:'厂商报价', current:'当前值', before:'变更前', after:'变更后', operator:'操作人', note:'备注', ticket:'工单'
}))

export function reviewFields(value: unknown) {
  const rows: {path:string; key:string; text:string}[] = []
  function visit(item: unknown, path: string[], keys: string[]) {
    if (item !== null && typeof item === 'object') {
      const entries=Object.entries(item)
      if (entries.length) {
        for (const [key, child] of entries) {
          const title=Array.isArray(item) ? '第 '+(Number(key)+1)+' 项' : labels.get(key) ?? key
          visit(child, [...path, title], [...keys, key])
        }
        return
      }
    }
    const text=item==null?'未设置':item===''?'空文本':typeof item==='object'?'无条目':typeof item==='boolean'?(item?'是':'否'):String(item)
    rows.push({path:path.join(' / ') || '内容', key:keys.join('.'), text})
  }
  visit(value, [], [])
  return rows
}
