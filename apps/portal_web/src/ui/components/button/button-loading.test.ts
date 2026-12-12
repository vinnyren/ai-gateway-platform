// @vitest-environment happy-dom
import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import ButtonLoading from './button-loading.vue'

// The loading spinner fetches its SVG from the Iconify API; stub it out in tests.
vi.mock('../icon/icon.vue', () => ({ default: { name: 'SIcon', render: () => null } }))

describe('SButtonLoading autoLoading', () => {
  it('stays loading and disabled until an async click handler settles', async () => {
    let resolve!: () => void
    const pending = new Promise<void>(r => {
      resolve = r
    })
    const wrapper = mount(ButtonLoading, {
      props: { autoLoading: true },
      attrs: { onClick: () => pending },
      slots: { default: '提交' }
    })
    const button = wrapper.get('button')

    await button.trigger('click')
    await flushPromises()
    expect(button.attributes('aria-busy')).toBe('true')
    expect(button.attributes('disabled')).toBeDefined()

    resolve()
    await flushPromises()
    expect(button.attributes('aria-busy')).toBeUndefined()
    expect(button.attributes('disabled')).toBeUndefined()
  })

  it('clears loading when the async click handler rejects', async () => {
    const errors: unknown[] = []
    let reject!: (e: Error) => void
    const pending = new Promise<void>((_, r) => {
      reject = r
    })
    const wrapper = mount(ButtonLoading, {
      props: { autoLoading: true },
      attrs: { onClick: () => pending },
      slots: { default: '提交' },
      global: { config: { errorHandler: (err: unknown) => errors.push(err) } }
    })
    const button = wrapper.get('button')

    await button.trigger('click')
    await flushPromises()
    expect(button.attributes('aria-busy')).toBe('true')

    reject(new Error('boom'))
    await flushPromises()
    expect(button.attributes('aria-busy')).toBeUndefined()
    // The handler's error still reaches the app instead of being swallowed.
    expect(errors).toEqual([new Error('boom')])
  })
})
