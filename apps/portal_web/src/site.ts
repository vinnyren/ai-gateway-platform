/** 启动时读取的站点配置：品牌（/brand/brand.json）与内控模块开关（/api/v1/web-config）。 */
import { reactive } from 'vue'

import { webConfig } from './auth'
import { applyBrand, DEFAULT_BRAND, parseBrand } from './brand'
import type { Brand } from './brand'

export const site = reactive<{ brand: Brand; liveLab: boolean; internalControl: boolean; customerLogin: boolean; recoveryLogin: boolean; ready: boolean }>({
  brand: DEFAULT_BRAND,
  liveLab: false,
  // 读到配置前先按关闭处理：白牌实例不会闪现内控入口
  internalControl: false,
  customerLogin: false,
  recoveryLogin: false,
  ready: false
})

let loading: Promise<void> | null = null

async function loadBrand(): Promise<Brand> {
  try {
    const r = await fetch('/brand/brand.json', { cache: 'no-cache' })
    const raw = r.ok ? await r.json() : null
    site.liveLab = window.location.origin === 'http://localhost:8890' && raw?.liveLab === true
    return parseBrand(raw)
  } catch {
    return DEFAULT_BRAND
  }
}

export function loadSite(): Promise<void> {
  loading ??= (async () => {
    const [brand, cfg] = await Promise.all([loadBrand(), webConfig().catch(() => null)])
    site.brand = brand
    site.internalControl = cfg?.internal_control_enabled ?? false
    site.recoveryLogin = Boolean(cfg?.recovery_issuer)
    site.customerLogin = Boolean(cfg?.customer_issuer)
    applyBrand(brand)
    site.ready = true
  })()
  return loading
}
