import { useEffect, useRef, useState, useContext, createContext, type ReactNode } from 'react'
import type { SiteConfig } from './site'
import {
  Copy as CopyIcon,
  Image as Picture,
  Clapperboard,
  Mic,
  AudioLines,
  Lightbulb,
  Music2,
  Film,
  Check,
  LoaderCircle,
  Search,
  X,
  ChevronRight,
  Link2,
  AlertCircle,
  ArrowLeft,
  Inbox,
  type LucideIcon,
} from 'lucide-react'
import {
  api,
  errorText,
  labels,
  terms,
  fileUrl,
  when,
  duration,
  intl,
  isNote,
  type Item,
  type Kind,
  type Person,
  type Consent,
} from './api'

export const icons: Record<Kind, LucideIcon> = {
  image: Picture,
  video: Clapperboard,
  voice: Mic,
  audio: AudioLines,
  idea: Lightbulb,
  douyin: Music2,
  work: Film,
}
export type AppState = {
  user: Person
  site: SiteConfig
  version: number
  refresh: () => void
  notify: (message: string) => void
  open: (id: number) => void
  create: (kind: Kind) => void
  profile: (p: Person) => void
  logout: () => void
}
export const AppContext = createContext<AppState>(null!)
export const useApp = () => useContext(AppContext)
export function useLoad<T>(path: string, version = 0) {
  const [data, setData] = useState<T>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const c = new AbortController()
    setError('')
    setBusy(true)
    api<T>(path, 'GET', undefined, c.signal)
      .then(
        (result) => {
          if (!c.signal.aborted) setData(result)
        },
        (e) => {
          if (!c.signal.aborted) setError(errorText(e))
        },
      )
      .finally(() => {
        if (!c.signal.aborted) setBusy(false)
      })
    return () => c.abort()
  }, [path, version, attempt])
  return { data, busy, error, retry: () => setAttempt((a) => a + 1) }
}
export function useDelayed<T>(value: T, delay = 230) {
  const [v, set] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => set(value), delay)
    return () => clearTimeout(t)
  }, [value, delay])
  return v
}
export function Brand() {
  return (
    <div className="brand">
      <img src="/fy/icon.svg" width="36" height="36" alt="" />
      方育素材中心
    </div>
  )
}
export function IconBox({ kind }: { kind: Kind }) {
  const Icon = icons[kind]
  return (
    <span className={'iconbox ' + kind}>
      <Icon size={23} strokeWidth={2} />
    </span>
  )
}
export function Avatar({ person }: { person: Person }) {
  return <span className="avatar">{Array.from(person.name)[0]}</span>
}
export function Spinner({ text = '正在加载' }: { text?: string }) {
  return (
    <div className="loading" role="status">
      <LoaderCircle className="spin" size={20} />
      {text}
    </div>
  )
}
export function ErrorLine({ error, retry }: { error: string; retry?: () => void }) {
  return error ? (
    <div role="alert" className="error">
      <AlertCircle size={17} />
      <span>{error}</span>
      {retry && (
        <button type="button" onClick={retry}>
          重试
        </button>
      )}
    </div>
  ) : null
}
export function Empty({
  title,
  desc,
  icon: Icon = Inbox,
  children,
}: {
  title: string
  desc?: string
  icon?: LucideIcon
  children?: ReactNode
}) {
  return (
    <div className="empty">
      <div className="empty-icon">
        <Icon size={31} />
      </div>
      <b>{title}</b>
      {desc && <p>{desc}</p>}
      {children}
    </div>
  )
}
export function Copy({ value, text = '复制' }: { value: string; text?: string }) {
  const [ok, setOK] = useState(false)
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setOK(true)
      setTimeout(() => setOK(false), 1800)
    } catch {
      window.prompt('请长按复制', value)
    }
  }
  return (
    <button className="link inline" type="button" onClick={copy}>
      {ok ? <Check size={16} /> : <CopyIcon size={16} />}
      {ok ? '已复制' : text}
    </button>
  )
}
export function Reveal({
  secret,
  label = '个人恢复码',
  desc,
}: {
  secret: string
  label?: string
  desc: string
}) {
  return (
    <div className="secret">
      <strong>{label}</strong>
      <div className="secretbox">
        <code>{secret}</code>
        <Copy value={secret} />
      </div>
      <p>{desc}</p>
    </div>
  )
}

export function SearchBox({
  text,
  onChange,
  placeholder,
}: {
  text: string
  onChange: (s: string) => void
  placeholder: string
}) {
  return (
    <div className="search">
      <Search size={19} />
      <input
        aria-label={placeholder}
        placeholder={placeholder}
        value={text}
        type="search"
        onChange={(e) => onChange(e.target.value)}
        maxLength={120}
      />
      {text && (
        <button type="button" aria-label="清空搜索" onClick={() => onChange('')}>
          <X size={17} />
        </button>
      )}
    </div>
  )
}

export function Sheet({
  title,
  close,
  back,
  children,
  busy = false,
  wide = false,
}: {
  title: string
  close: () => void
  back?: () => void
  children: ReactNode
  busy?: boolean
  wide?: boolean
}) {
  const el = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const node = el.current!
    node.showModal()
    node.querySelector<HTMLElement>('.sheet-close')?.focus({ preventScroll: true })
    return () => node.close()
  }, [])
  return (
    <dialog
      className={'sheet' + (wide ? ' wide' : '')}
      ref={el}
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault()
        if (!busy) (back || close)()
      }}
      onClick={(e) => {
        if (e.target === el.current && !busy) {
          const box = el.current.getBoundingClientRect()
          if (e.clientX < box.left || e.clientX > box.right || e.clientY < box.top || e.clientY > box.bottom)
            close()
        }
      }}
    >
      <div className="sheet-inner">
        <header className="sheet-head">
          {back && (
            <button type="button" className="plain" disabled={busy} onClick={back} aria-label="返回">
              <ArrowLeft size={21} />
            </button>
          )}
          <h2>{title}</h2>
          <button
            className="plain sheet-close"
            type="button"
            aria-label="关闭"
            onClick={close}
            disabled={busy}
          >
            <X size={22} />
          </button>
        </header>
        {children}
      </div>
    </dialog>
  )
}

export function Thumb({ item }: { item: Item }) {
  return (
    <div className={'thumb ' + item.kind}>
      {item.poster && !item.withdrawn ? (
        <img loading="lazy" alt="" src={fileUrl(item, 'poster')} />
      ) : (
        <IconBox kind={item.kind} />
      )}
      {item.duration > 0 && <small>{duration(item.duration)}</small>}
    </div>
  )
}
export function EntryRow({ item, onClick }: { item: Item; onClick?: () => void }) {
  const { user, open } = useApp()
  const work = item.kind === 'work'
  return (
    <button className="entry" type="button" onClick={onClick || (() => open(item.id))}>
      <Thumb item={item} />
      <span className="entry-main">
        <b>{item.title}</b>
        <span className="entry-by">
          {(user.role === 'admin' || user.source_admin) && (
            <strong>
              {item.owner_name}
              <i>·</i>
            </strong>
          )}
          {labels[item.kind]}
          <i>·</i>
          {when(item.created_at)}
        </span>
        {item.preview_only ? (
          <span className="entry-meta">
            {isNote(item.kind) ? '小捷同步' : '小捷预览'} · {item.source_code || item.code}
            {!work && !isNote(item.kind) && ' · ' + terms[item.consent]}
          </span>
        ) : work ? (
          <span className="entry-meta">
            {item.source_count} 项关联 · 站内 {intl(item.views)} 次 · 外部{' '}
            {item.external_views === null ? '未填' : intl(item.external_views) + ' 次'}
          </span>
        ) : (
          <span className="entry-meta">
            {item.code}
            {!isNote(item.kind) && ' · ' + terms[item.consent]}
            {item.work_count > 0 && ' · 已用在 ' + item.work_count + ' 条成片'}
          </span>
        )}
      </span>
      <span className="entry-side">
        {item.withdrawn ? (
          <span className="tag warn">已下架</span>
        ) : item.restricted ? (
          <span className="tag warn">已停用</span>
        ) : item.preview_only ? null : user.role === 'employee' && !work ? (
          <span className="tag good">{isNote(item.kind) ? '已提交' : '已上传'}</span>
        ) : !work && item.work_count > 0 ? (
          <Link2 size={17} className="accent" />
        ) : null}
        <ChevronRight size={17} />
      </span>
    </button>
  )
}
export function Scope({ value, onChange }: { value: Consent | ''; onChange: (mode: Consent) => void }) {
  return (
    <fieldset className="scope">
      <legend>允许团队如何使用？</legend>
      {(['reference', 'production', 'synthesis'] as const).map((mode, i) => (
        <label key={mode} className={mode === value ? 'selected' : ''}>
          <input
            type="radio"
            name="scope"
            value={mode}
            checked={mode === value}
            onChange={() => onChange(mode)}
          />
          <span>
            <b>{terms[mode]}</b>
            <small>
              {
                [
                  '供内部查看和下载参考，不用于成片',
                  '可用于方育营销视频，不合成形象或音色',
                  '可剪辑，也可用我的形象或声音生成营销视频',
                ][i]
              }
            </small>
          </span>
        </label>
      ))}
    </fieldset>
  )
}
