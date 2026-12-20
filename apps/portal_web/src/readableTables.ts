import type { ObjectDirective } from 'vue'

// Both Vean and hand-written report tables can appear long after the route mounts.
// Only add a tab stop when there's actually data to pan through.
const cleanup = new WeakMap<HTMLElement, () => void>()
export const vReadableTables: ObjectDirective<HTMLElement> = {
  mounted(root) {
    const tracked = new Set<HTMLElement>()
    const owned = new WeakSet<HTMLElement>()
    function update(box: HTMLElement) {
      if (box.scrollWidth > box.clientWidth + 1 || box.scrollHeight > box.clientHeight + 1) {
        if (!box.hasAttribute('tabindex')) {
          box.tabIndex = 0
          owned.add(box)
        }
      } else if (owned.has(box)) {
        box.removeAttribute('tabindex')
        owned.delete(box)
      }
    }
    const resize = new ResizeObserver((entries) => {
      for (const { target } of entries) update(target as HTMLElement)
    })
    let frame = 0
    function scan() {
      frame = 0
      const next = new Set<HTMLElement>()
      for (const el of Array.from(root.querySelectorAll<HTMLElement>('table, pre'))) {
        if (
          el.tagName === 'TABLE' &&
          !el.hasAttribute('aria-label') &&
          !el.hasAttribute('aria-labelledby') &&
          !el.querySelector('caption')
        ) {
          const heading = el
            .closest('.work-panel, section')
            ?.querySelector('h2, h3, [data-vean-card-title], h1')
          const columns = Array.from(el.querySelectorAll('thead th'))
            .slice(0, 3)
            .map((th) => th.textContent?.trim())
            .filter(Boolean)
          // Column names are announced by <th>. Repeating them in the label
          // made the table indistinguishable from its own filter fields.
          const label = heading?.textContent?.trim() || columns.join('，')
          if (label) el.setAttribute('aria-label', label)
        }
        for (let box: HTMLElement | null = el; box && box !== root; box = box.parentElement) {
          if (!/auto|scroll/.test(getComputedStyle(box).overflowX)) continue
          next.add(box)
          if (!tracked.has(box)) {
            resize.observe(box)
            tracked.add(box)
          }
          update(box)
          break
        }
      }
      for (const box of tracked) {
        if (next.has(box)) continue
        if (owned.has(box)) box.removeAttribute('tabindex')
        resize.unobserve(box)
        tracked.delete(box)
      }
    }
    const observer = new MutationObserver((records) => {
      if (
        !frame &&
        records.some(
          (r) =>
            (r.target as Element).closest('table, pre') ||
            Array.from(r.addedNodes)
              .concat(Array.from(r.removedNodes))
              .some((n) => n instanceof Element && (n.matches('table, pre') || n.querySelector('table, pre')))
        )
      ) {
        frame = requestAnimationFrame(scan)
      }
    })
    observer.observe(root, { childList: true, subtree: true })
    scan()
    cleanup.set(root, () => {
      cancelAnimationFrame(frame)
      observer.disconnect()
      resize.disconnect()
    })
  },
  unmounted(root) {
    cleanup.get(root)?.()
    cleanup.delete(root)
  }
}
