/** third-party-licenses.json 的结构（tools/license_gate/notices.py 生成）。 */
export interface LicenseComponent {
  ecosystem: 'PyPI' | 'npm'
  name: string
  version: string
  license: string
  /** 许可证原文的编号，原文在 texts 里，按内容去重 */
  texts: string[]
}

export interface LicenseNotices {
  components: LicenseComponent[]
  images: { ecosystem: 'container'; name: string; license: string }[]
  texts: Record<string, string>
}

/** 按来源与关键字（名称或许可证，不区分大小写）筛选。ecosystem 为 'all' 时不按来源筛。 */
export function filterComponents(
  components: LicenseComponent[],
  keyword: string,
  ecosystem: string
): LicenseComponent[] {
  const k = keyword.trim().toLowerCase()
  return components.filter(
    c =>
      (ecosystem === 'all' || c.ecosystem === ecosystem) &&
      (!k || c.name.toLowerCase().includes(k) || c.license.toLowerCase().includes(k))
  )
}
