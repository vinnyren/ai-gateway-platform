/**
 * 品牌配置（方案 5.14、ADR-0003、ADR-0020）：一个品牌一套部署，品牌差异不进镜像。
 * 运行时读取 /brand/brand.json —— 镜像里是中性默认值，Helm chart 用 ConfigMap 覆盖整个 /brand 目录
 * （brand.json、Logo、favicon），同一镜像换 values 即换品牌。
 */

export interface BrandLink {
  label: string
  url: string
}

export interface Brand {
  /** 产品名：页头、浏览器标题 */
  name: string
  /** Logo 地址（同源，通常是 /brand/ 下的文件）；为空只显示产品名 */
  logo: string
  /** 浏览器标签图标；为空用默认 */
  favicon: string
  /** 主色（#rgb / #rrggbb），为空用主题默认色 */
  primaryColor: string
  /** 页脚：版权文字、ICP 备案号、链接 */
  footerText: string
  icp: string
  links: BrandLink[]
  /** 客服联系方式，显示在页脚 */
  supportEmail: string
  supportPhone: string
}

export const DEFAULT_BRAND: Brand = {
  name: 'AI 网关',
  logo: '',
  favicon: '',
  primaryColor: '',
  footerText: '',
  icp: '',
  links: [],
  supportEmail: '',
  supportPhone: ''
}

const HEX = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i

function str(value: unknown, max = 200): string {
  return typeof value === 'string' ? value.trim().slice(0, max) : ''
}

/** 只接受同源路径（/ 开头、不是 //），Logo 与图标不从外部加载（CSP img-src 'self'） */
function samePath(value: unknown): string {
  const s = str(value, 500)
  return s.startsWith('/') && !s.startsWith('//') && !/[\\\s]/.test(s) ? s : ''
}

function httpUrl(value: unknown): string {
  const s = str(value, 500)
  try {
    const url = new URL(s)
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.toString() : ''
  } catch {
    return ''
  }
}

/** 校验并补齐 brand.json；不认识或不合法的字段回落到默认值，不让一份写错的 ConfigMap 弄坏页面 */
export function parseBrand(raw: unknown): Brand {
  const o = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const links = Array.isArray(o.links) ? o.links : []
  return {
    name: str(o.name, 40) || DEFAULT_BRAND.name,
    logo: samePath(o.logo),
    favicon: samePath(o.favicon),
    primaryColor: HEX.test(str(o.primaryColor)) ? str(o.primaryColor) : '',
    footerText: str(o.footerText),
    icp: str(o.icp, 60),
    links: links
      .map((l) => (l && typeof l === 'object' ? (l as Record<string, unknown>) : {}))
      .map((l) => ({ label: str(l.label, 40), url: httpUrl(l.url) }))
      .filter((l) => l.label && l.url)
      .slice(0, 10),
    supportEmail: str(o.supportEmail, 100),
    supportPhone: str(o.supportPhone, 40)
  }
}

/** 把品牌应用到文档：标题、图标、主色（覆盖组件库的 --primary） */
export function applyBrand(brand: Brand, doc: Document = document): void {
  doc.title = brand.name
  if (brand.favicon) {
    let link = doc.querySelector<HTMLLinkElement>('link[rel="icon"]')
    if (!link) {
      link = doc.createElement('link')
      link.rel = 'icon'
      doc.head.appendChild(link)
    }
    link.href = brand.favicon
  }
  const style = doc.documentElement.style
  if (brand.primaryColor) {
    const color = brandChannels(brand.primaryColor)
    style.setProperty('--primary', color.hsl)
    style.setProperty('--primary-foreground', color.light ? '220 55% 9%' : '0 0% 100%')
    style.setProperty('--ink', color.light ? 'hsl(220 55% 12%)' : 'hsl(var(--primary))')
  } else {
    for (const key of ['--primary', '--primary-foreground', '--ink']) style.removeProperty(key)
  }
}

// Vean 将颜色变量插入 hsl(var(--primary) / 透明度)，因此变量不能直接用十六进制。
export function brandChannels(hex: string) {
  if (!HEX.test(hex)) throw new Error('品牌颜色格式无效')
  const digits =
    hex.length === 4
      ? hex
          .slice(1)
          .split('')
          .map((d) => d + d)
          .join('')
      : hex.slice(1)
  const rgb = [0, 2, 4].map((i) => parseInt(digits.slice(i, i + 2), 16) / 255)
  const [r, g, b] = rgb
  const max = Math.max(...rgb)
  const min = Math.min(...rgb)
  const delta = max - min
  const l = (min + max) / 2
  const s = delta === 0 ? 0 : delta / (1 - Math.abs(2 * l - 1))
  const h = delta === 0 ? 0 : max === r ? (g - b) / delta : max === g ? (b - r) / delta + 2 : (r - g) / delta + 4
  const [red, green, blue] = rgb.map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
  return {
    hsl: [(60 * h + 360) % 360, s * 100 + '%', l * 100 + '%'].join(' '),
    light: 0.2126 * red + 0.7152 * green + 0.0722 * blue > 0.18
  }
}
