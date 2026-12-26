export const API = '/fy/api'
export type Kind = 'image' | 'video' | 'voice' | 'audio' | 'idea' | 'douyin' | 'work'
export type Filter = Kind | 'all' | 'media' | 'inspiration'
export type Consent = 'reference' | 'production' | 'synthesis'
export type Usage = '形象合成' | '声音复刻' | '画面' | '原声' | '配乐' | '灵感'
export type Source = { id: number; usage: Usage }
export type Person = {
  id: number
  username: string
  name: string
  department: string
  role: 'admin' | 'employee'
  active: boolean
  created_at: string
  counts?: { media: number; idea: number; douyin: number; work: number }
}
export type AuthResult = { user: Person; recovery_code?: string }
export type Item = {
  id: number
  user_id: number
  code: string
  kind: Kind
  owner_name: string
  department: string
  title: string
  body: string
  tags: string
  url: string
  filename: string
  consent: Consent
  created_at: string
  size: number
  width: number
  height: number
  duration: number
  poster: boolean
  ai_text: string
  ai_status: 'pending' | 'ready' | 'failed' | 'none'
  preview_status: 'ready' | 'pending' | 'failed'
  restricted: boolean
  views: number
  external_views: number | null
  external_at: string | null
  source_count: number
  work_count: number
}
export type Linked = Item & { usage: Usage }
export type Detail = Item & { sources: Linked[]; works: Linked[] }
export type Page<T> = { items: T[]; page: number; limit: number; total: number }
export type Stats = {
  media: number
  idea: number
  douyin: number
  work: number
  views: number
  employees: number
  external_views: number
  external_count: number
}
export type UploadMeta = {
  kind: Kind
  title?: string
  body?: string
  consent?: Consent
  sources?: Source[]
  external_views?: number | null
  url?: string
  tags?: string
}
export const labels: Record<Filter, string> = {
  image: '图片',
  voice: '人声',
  audio: '音频',
  video: '视频',
  idea: '创意',
  douyin: '抖音推荐',
  work: '成片',
  media: '素材',
  inspiration: '灵感',
  all: '全部',
}
export const terms: Record<Consent, string> = {
  reference: '仅供内部参考',
  production: '允许原片剪辑',
  synthesis: '允许 AI 合成',
}
export const isNote = (kind: Kind) => kind === 'idea' || kind === 'douyin'
export const intl = (n: number) => n.toLocaleString('zh-CN')
export const when = (s: string, year = false) =>
  new Date(s).toLocaleString('zh-CN', {
    year: year ? 'numeric' : undefined,
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
export const duration = (n: number) => Math.floor(n / 60) + ':' + String(Math.floor(n % 60)).padStart(2, '0')
export const weight = (n: number) =>
  n < 1024 * 1024
    ? Math.max(1, Math.round(n / 1024)) + ' KB'
    : n < 1024 ** 3
      ? (n / 1024 ** 2).toFixed(1) + ' MB'
      : (n / 1024 ** 3).toFixed(2) + ' GB'
export const fileUrl = (item: Item, action = 'file') => API + '/items/' + item.id + '/' + action
export const errorText = (e: unknown) =>
  e instanceof TypeError
    ? '连接中断，请检查网络后重试'
    : e instanceof Error
      ? e.message
      : '操作未完成，请重试'

export class HttpError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message)
  }
}
export async function api<T = Record<string, unknown>>(
  path: string,
  method = 'GET',
  value?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const res = await fetch(API + path, {
    method,
    headers: value === undefined ? {} : { 'Content-Type': 'application/json' },
    body: value === undefined ? undefined : JSON.stringify(value),
    signal,
  })
  const content = res.headers.get('content-type')?.includes('application/json') ? await res.json() : null
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith('/auth/')) window.dispatchEvent(new Event('fy-expired'))
    throw new HttpError(
      res.status,
      content?.error || (res.status === 429 ? '尝试次数较多，请稍后再试' : '服务暂时不可用，请重试'),
    )
  }
  return content
}
export function params(values: Record<string, string | number | undefined>) {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(values)) if (v !== undefined && v !== '') q.set(k, String(v))
  return '?' + q
}

type UploadSession = {
  id: string
  offset: number
  chunk_size: number
  item_id?: number
  storage?: 'local' | 'oss'
}
type SignedPart = { url: string; headers: Record<string, string> }

function sendPart(path: string, part: Blob, start: number, update: (value: number) => void) {
  return new Promise<number>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('PATCH', API + path)
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.setRequestHeader('Upload-Offset', String(start))
    xhr.responseType = 'json'
    xhr.upload.onprogress = (e) => update(start + e.loaded)
    xhr.timeout = 150000
    xhr.onload = () => {
      if (xhr.status === 401) window.dispatchEvent(new Event('fy-expired'))
      if (xhr.status === 200) resolve(xhr.response.offset)
      else reject(new HttpError(xhr.status, xhr.response?.error || '上传未完成，请重试'))
    }
    xhr.onerror = xhr.ontimeout = () => reject(new Error('上传中断，重试可继续'))
    xhr.send(part)
  })
}
async function sendOssPart(path: string, part: Blob, start: number, update: (value: number) => void) {
  const range = { offset: start, size: part.size }
  const grant = await api<SignedPart>(path + '/part', 'POST', range)
  // Keep signed URLs, storage responses and browser exceptions out of user-facing errors.
  await new Promise<void>((resolve, reject) => {
    const url = new URL(grant.url)
    if (url.protocol !== 'https:' || url.origin === window.location.origin || url.username || url.password) {
      reject()
      return
    }
    const xhr = new XMLHttpRequest()
    xhr.open('PUT', grant.url)
    xhr.withCredentials = false
    for (const [name, value] of Object.entries(grant.headers)) xhr.setRequestHeader(name, value)
    xhr.upload.onprogress = (e) => update(start + e.loaded)
    xhr.timeout = 150000
    xhr.onload = () => (xhr.status >= 200 && xhr.status < 300 ? resolve() : reject())
    xhr.onerror = xhr.ontimeout = xhr.onabort = () => reject()
    xhr.send(part)
  }).catch(() => {
    throw new Error('分片直传未完成，重试可继续')
  })
  const { offset } = await api<{ offset: number }>(path + '/confirm', 'POST', range)
  if (offset !== start + part.size) throw new Error('上传进度尚未确认，请重试')
  return offset
}
async function fingerprint(file: File, userId: number, meta: UploadMeta) {
  const head = new TextEncoder().encode(
    JSON.stringify([userId, file.name, file.size, file.lastModified, meta]),
  )
  const sample = new Blob([head, file.slice(0, 65536), file.slice(-65536)])
  const hash = await crypto.subtle.digest('SHA-256', await sample.arrayBuffer())
  return 'fy:upload:' + Array.from(new Uint8Array(hash), (b) => b.toString(16).padStart(2, '0')).join('')
}
export async function upload(file: File, userId: number, meta: UploadMeta, progress: (n: number) => void) {
  if (!file.size || file.size > 2 * 1024 ** 3) throw new Error('请选择非空且不超过 2 GB 的文件')
  const key = await fingerprint(file, userId, meta)
  let job: UploadSession | undefined
  const previous = localStorage.getItem(key)
  if (previous) {
    try {
      job = await api<UploadSession>('/uploads/' + previous)
    } catch (e) {
      if (!(e instanceof HttpError && e.status === 404)) throw e
    }
  }
  if (!job) {
    job = await api<UploadSession>('/uploads', 'POST', { ...meta, filename: file.name, size: file.size })
    localStorage.setItem(key, job.id)
  }
  const path = '/uploads/' + job.id
  const storage = job.storage ?? 'local'
  if (storage !== 'local' && storage !== 'oss') throw new Error('不支持此上传方式，请刷新页面')
  const transfer = storage === 'oss' ? sendOssPart : sendPart
  const update = (n: number) => progress(Math.min(99, Math.floor((100 * n) / file.size)))
  let tries = 0
  while (job.offset < file.size) {
    const start = job.offset
    try {
      job.offset = await transfer(path, file.slice(start, start + job.chunk_size), start, update)
      tries = 0
    } catch (e) {
      if (tries++ >= 2 || (e instanceof HttpError && e.status !== 409)) throw e
      await new Promise((r) => setTimeout(r, 900 * tries))
      job = await api<UploadSession>(path)
      if ((job.storage ?? 'local') !== storage) throw new Error('上传方式已变更，请重新选择文件')
    }
    update(job.offset)
  }
  const item = await api<Detail>(path + '/finish', 'POST', {})
  localStorage.removeItem(key)
  progress(100)
  return item
}
