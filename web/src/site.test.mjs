// Run with Node 22.18+ via "node --test web/src/site.test.mjs".
import assert from 'node:assert/strict'
import test from 'node:test'
import { siteConfig, sourceCode, sourceItem, synced } from './site.ts'

const management = new URL('https://manage.example.test/fy/')
const source = 'https://upload.example.test/fy/'
const config = {
  site: 'management',
  login_url: '/fy/api/sso/start',
  continue_url: '/fy/api/sso/continue',
  source_url: source,
}

test('only the correct same-origin handoff is enabled for each site', () => {
  assert.deepEqual(siteConfig(config, management), { ...config, continue_url: null })
  assert.deepEqual(siteConfig({ ...config, site: 'source' }, new URL(source)), {
    ...config, site: 'source', login_url: null, source_url: null,
  })
  assert.equal(siteConfig({ ...config, login_url: '//elsewhere.test' }, management).login_url, null)
  assert.equal(siteConfig({ ...config, site: 'source', continue_url: '/redirect' }, new URL(source)).continue_url, null)
})

test('source links never use a local test address over HTTP from production, credentials or a redirect path', () => {
  for (const source_url of [
    management.href, 'http://localhost:8080/fy/', 'javascript:alert(1)', 'https://x@upload.example.test/fy/',
    source + '?next=foo', source + '#foo', source + 'redirect', '/fy/',
  ]) {
    assert.equal(siteConfig({ ...config, source_url }, management).source_url, null)
  }
})

test('source searches use the original numbered entry and correct list', () => {
  assert.equal(sourceItem(source, { kind: 'image', source_code: 'M000041' }), source + '#library/M000041')
  assert.equal(sourceItem(source, { kind: 'work', source_code: 'W000049' }), source + '#works/W000049')
  assert.equal(sourceItem(source, { kind: 'idea', source_code: 'I000050' }), source + '#library/I000050')
  assert.equal(sourceCode('D000055'), 'D000055')
  assert.equal(sourceCode('M000041/other'), '')
  assert.equal(sourceItem(source, { kind: 'image' }), source + '#library')
})

test('only reserved mirror usernames opt out of local account controls', () => {
  assert.equal(synced({ username: 'cn:17' }), true)
  assert.equal(synced({ username: 'cn17' }), false)
})
