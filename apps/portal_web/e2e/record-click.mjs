// Only compiler-assigned control IDs. Never write request bodies, typed credentials or page text.
import { appendFileSync } from 'node:fs'

export function recordClick(message) {
  const output = process.env.PORTAL_CONTROL_FILE
  if (!output || message.type() !== 'debug') return
  const match = /^portal-control ([\w/.-]+\.vue:\d+:[\w-]+@\d+)$/.exec(message.text())
  if (match) appendFileSync(output, match[1] + '\n', { mode: 0o600 })
}
