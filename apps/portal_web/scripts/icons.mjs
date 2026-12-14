// 组件库在运行时按名字向 api.iconify.design 取图标；生产 CSP（connect-src 'self'）不允许，
// 内网部署也访问不到。这里把用到的图标从本地图标集抽成一个小 JSON 随包发布，启动时注册。
//
//   node scripts/icons.mjs          重新生成 src/ui/icons.generated.json
//   node scripts/icons.mjs --check  只检查是否齐全（测试里调用）
import { readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { getIcons } from '@iconify/utils'

const root = fileURLToPath(new URL('..', import.meta.url))
const OUT = join(root, 'src/ui/icons.generated.json')
const SETS = {
  lucide: '@iconify-json/lucide',
  'svg-spinners': '@iconify-json/svg-spinners'
}
const NAME = new RegExp(`["'\`](${Object.keys(SETS).join('|')}):([a-z0-9-]+)`, 'g')
const SCAN = ['src', 'node_modules/@vean/aria/dist']

function* files(dir) {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry)
    if (statSync(path).isDirectory()) yield* files(path)
    else if (/\.(vue|ts|js|mjs)$/.test(entry) && !entry.endsWith('.generated.json')) yield path
  }
}

export function usedIcons() {
  const used = {}
  for (const dir of SCAN) {
    for (const file of files(join(root, dir))) {
      for (const [, prefix, name] of readFileSync(file, 'utf8').matchAll(NAME)) {
        ;(used[prefix] ??= new Set()).add(name)
      }
    }
  }
  return used
}

export function build() {
  const used = usedIcons()
  const collections = []
  for (const [prefix, pkg] of Object.entries(SETS)) {
    if (!used[prefix]) continue
    const dir = join(root, 'node_modules', pkg)
    const set = JSON.parse(readFileSync(join(dir, 'icons.json'), 'utf8'))
    const info = JSON.parse(readFileSync(join(dir, 'info.json'), 'utf8'))
    const subset = getIcons(set, [...used[prefix]].sort(), true)
    if (!subset) throw new Error(`no icons from ${prefix}`)
    const missing = [...used[prefix]].filter(name => !subset.icons[name] && !subset.aliases?.[name])
    if (missing.length) throw new Error(`${prefix} lacks ${missing.join(', ')}`)
    // 保留图标集的作者与许可证信息（ISC / MIT 要求随副本保留版权声明）
    collections.push({ ...subset, info: { name: info.name, author: info.author, license: info.license } })
  }
  return JSON.stringify(collections, null, 1) + '\n'
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const next = build()
  if (process.argv.includes('--check')) {
    if (readFileSync(OUT, 'utf8') !== next) {
      console.error('src/ui/icons.generated.json 已过期：执行 pnpm gen:icons')
      process.exit(1)
    }
  } else {
    writeFileSync(OUT, next)
  }
}
