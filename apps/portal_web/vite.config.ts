import { URL, fileURLToPath } from 'node:url'
import { defineConfig } from 'vitest/config'
import Vue from '@vitejs/plugin-vue'
import UnoCSS from 'unocss/vite'
import Components from 'unplugin-vue-components/vite'
import UiResolver from './src/ui/resolver/index.ts'

export default defineConfig({
  resolve: {
    tsconfigPaths: true
  },
  plugins: [
    Vue(),
    UnoCSS(),
    Components({
      dts: fileURLToPath(new URL('./src/typings/components.d.ts', import.meta.url)),
      resolvers: [UiResolver()]
    })
  ],
  server: {
    proxy: {
      // 后端路由前缀即 /api/v1，原样转发
      '/api': { target: 'http://localhost:8000' }
    }
  },
  test: {
    environment: 'node'
  }
})
