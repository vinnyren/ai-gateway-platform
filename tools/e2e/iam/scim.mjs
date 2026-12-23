import fs from 'node:fs'
import crypto from 'node:crypto'
const options = JSON.parse(fs.readFileSync('./node_modules/scimgateway/config/plugin-loki.json'))
const gw = options.scimgateway
const bearer = crypto.randomBytes(24).toString('hex')
gw.localhostonly = true
gw.port = 38135
gw.auth.basic = []
gw.auth.bearerToken[0].token = bearer
gw.certificate.key = 'k.key'
gw.certificate.cert = 'k.crt'
fs.writeFileSync('scim-token', bearer, { mode: 0o600 })
fs.writeFileSync('./config/plugin-loki.json', JSON.stringify(options), { mode: 0o600 })
await import('./lib/plugin-loki.ts')
