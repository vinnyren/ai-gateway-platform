import type { Plugin } from 'vite'

// 仅在隔离 E2E 构建启用。每个模板位置有独立编号，重复行共享，确认和取消分别计数。
export function buttonCoverage(): Plugin {
  const entries: string[] = []
  return {
    name: 'portal-button-coverage',
    enforce: 'pre',
    apply: 'build',
    transform(source, id) {
      if (!id.endsWith('.vue') || !id.includes('/src/') || id.includes('/node_modules/')) return
      const file = id.split('/src/').at(-1)!
      if (file.startsWith('ui/')) return
      let code = source.replace(/<(button|SButton|ActionDialog)\b/g, (start, tag, offset) => {
        const line = source.slice(0, offset).split('\n').length
        const column = offset - source.lastIndexOf('\n', offset)
        const name = `${file}:${line}:${tag}@${column}`
        if (entries.includes(name)) throw new Error('按钮位置重复 ' + name)
        entries.push(name)
        return `${start} data-gw-control="${name}"`
      })
      if (file === 'staff/ActionDialog.vue') {
        code = code.replace(' @click="show"', ` :data-gw-opener="$attrs['data-gw-control']" @click="show"`)
      }
      return { code, map: null }
    },
    transformIndexHtml() {
      return [{
        tag: 'script', injectTo: 'head',
        children: `document.addEventListener('click', e => {
          if (!e.isTrusted) return
          const el = e.target.closest('[data-gw-control]')
          if (el && !el.matches(':disabled, [aria-disabled=true]')) {
            for (const key of ['gwControl','gwOpener']) if (el.dataset[key]) console.debug('portal-control ' + el.dataset[key])
          }
        }, true)`
      }]
    },
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: 'buttons.json', source: JSON.stringify(entries.sort()) })
    }
  }
}
