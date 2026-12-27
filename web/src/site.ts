export type SiteConfig = {
  site: 'standalone' | 'source' | 'management'
  source_url: string | null
  login_url: string | null
  continue_url: string | null
}

export const standalone: SiteConfig = {
  site: 'standalone',
  source_url: null,
  login_url: null,
  continue_url: null,
}

function sourceRoot(value: string | null, current: URL) {
  if (!value) return null
  let url: URL
  try {
    url = new URL(value)
  } catch {
    return null
  }
  const local = (hostname: string) => ['localhost', '127.0.0.1', '[::1]'].includes(hostname)
  const testing = url.protocol === 'http:' && local(url.hostname) && local(current.hostname)
  if (url.protocol !== 'https:' && !testing) return null
  return url.origin !== current.origin && url.href === url.origin + '/fy/' ? url.href : null
}

// Login handoffs stay on fixed, same-origin endpoints. Only explicit links use the source origin.
export function siteConfig(config: SiteConfig, current: URL): SiteConfig {
  if (config.site === 'source') {
    return {
      ...standalone,
      site: 'source',
      continue_url: config.continue_url === '/fy/api/sso/continue' ? config.continue_url : null,
    }
  }
  if (config.site !== 'management') return standalone
  return {
    ...standalone,
    site: 'management',
    source_url: sourceRoot(config.source_url, current),
    login_url: config.login_url === '/fy/api/sso/start' ? config.login_url : null,
  }
}

export const synced = (p: { username: string }) => p.username.startsWith('cn:')
export const sourceCode = (code?: string) => code && /^[MIDW]\d{1,18}$/.test(code) ? code : ''
export function sourceItem(root: string, item: { kind: string; source_code?: string }) {
  const route = item.kind === 'work' ? 'works' : 'library'
  const code = sourceCode(item.source_code)
  return root + '#' + route + (code ? '/' + code : '')
}
