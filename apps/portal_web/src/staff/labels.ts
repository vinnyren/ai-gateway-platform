/** 后台用到的枚举中文名。没有对应名称的原样显示。 */
const APPROVAL_TYPES: Record<string, string> = {
  department_budget: '部门预算调整',
  org_content_sample: '客户正文限期采样',
  department_content_retention: '内容留存开关',
  content_access: '内容调阅',
  price_book_publish: '价目表发布',
  plan_publish: '套餐发布',
  ledger_adjust: '手工调账',
  credit_set: '授信设置',
  payment_credit: '对公转账入账',
  redeem_batch_create: '兑换码生成',
  refund_approve: '退款',
  statement_settle: '账单核销',
  overdue_waiver: '逾期宽限',
  lens_export:'追踪证据导出',
  lens_guard: '智能观测护栏',
  moderation_appeal: '内容误判申诉',
  org_unfreeze: '违规解冻'
}

const STATUSES: Record<string, string> = {
  pending: '待处理',
  approved: '已批准',
  applied: '已生效',
  rejected: '已驳回',
  cancelled: '已撤回',
  active: '正常',
  disabled: '已停用',
  verified: '已通过',
  none: '未提交',
  sent: '已发送',
  failed: '失败',
  skipped: '已跳过',
  retired: '已下架',
  healthy: '正常',
  degraded: '异常',
  idle: '无调用',
  insufficient: '样本不足',
  requested: '待审批',
  completed: '已完成',
  frozen: '冻结',
  overdue_suspended: '逾期停用',
  closed: '已关闭',
  issued: '待付款',
  settled: '已结清',
  created: '待支付',
  paid: '已支付',
  credited: '已入账',
  revoked: '已吊销',
  submitted: '待核实',
  suspended: '挂起待核',
  refunded: '已退款',
  archived: '已归档'
}

const SCOPES: Record<string, string> = {
  all: '全部',
  department_tree: '本部门及下属',
  department: '本部门'
}

const ROLES: Record<string, string> = {
  platform_admin: '平台管理员',
  finance: '财务',
  operations: '运营',
  auditor: '审计员',
  compliance: '合规',
  dept_admin: '团队管理员（部门）',
  dept_member: '开发者（部门成员）',
  org_admin: '组织管理员',
  org_member: '开发者（组织成员）'
}

export const approvalType = (t: string) => APPROVAL_TYPES[t] ?? t
export const staffStatus = (s: string) => STATUSES[s] ?? s
export const scopeLabel = (s: string) => SCOPES[s] ?? s
export const roleLabel = (r: string) => ROLES[r] ?? r

export const SCOPE_ITEMS = Object.entries(SCOPES).map(([value, label]) => ({ value, label }))

/** 状态 → 标签颜色 */
export function statusColor(s: string): 'success' | 'warning' | 'destructive' | 'info' | 'secondary' {
  if (['active', 'applied', 'approved', 'verified', 'sent', 'healthy', 'credited', 'settled', 'completed', 'paid', 'refunded'].includes(s)) return 'success'
  if (['pending', 'requested', 'issued', 'created', 'idle', 'submitted'].includes(s)) return 'info'
  if (['rejected', 'failed', 'frozen', 'degraded', 'overdue_suspended', 'revoked', 'suspended'].includes(s)) return 'destructive'
  if (['disabled', 'skipped', 'cancelled', 'retired', 'closed', 'archived'].includes(s)) return 'secondary'
  return 'warning'
}
