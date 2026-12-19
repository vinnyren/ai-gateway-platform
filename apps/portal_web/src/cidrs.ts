/** 令牌来源 IP 白名单：输入框里逗号、空格、换行都算分隔；空表示不限来源。校验在服务端做。 */
export function parseCidrs(text: string): string[] {
  return text.split(/[\s,，、;；]+/).filter(Boolean)
}

export function formatCidrs(cidrs: readonly string[] | undefined): string {
  return cidrs && cidrs.length ? cidrs.join('、') : '不限'
}
