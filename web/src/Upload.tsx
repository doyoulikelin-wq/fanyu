import { useEffect, useRef, useState, type FormEvent } from 'react'
import {
  Camera,
  Check,
  ChevronRight,
  ChevronLeft,
  CheckCircle2,
  FileUp,
  FolderOpen,
  LoaderCircle,
  Mic,
  Plus,
  RotateCcw,
  Square,
  Trash2,
  X,
} from 'lucide-react'
import {
  api,
  duration,
  errorText,
  isNote,
  labels,
  params,
  terms,
  upload,
  weight,
  type Consent,
  type Detail,
  type Item,
  type Kind,
  type Linked,
  type Page,
  type Source,
  type Usage,
} from './api'
import {
  ErrorLine,
  IconBox,
  Scope,
  SearchBox,
  Sheet,
  Spinner,
  Thumb,
  useApp,
  useDelayed,
  useLoad,
} from './ui'

const accept = {
  image: 'image/*,.heic,.heif,.avif',
  video: 'video/*,.mov,.mkv',
  audio: 'audio/*,.m4a,.aac,.wav,.opus',
  voice: 'audio/*,.m4a,.aac,.wav,.opus',
  work: 'video/*,.mov,.mkv',
}
const helper = {
  image: '拍摄或选择照片，可一次选多张。',
  video: '实拍门店、商品或个人视频，可多选。',
  audio: '上传环境声、配乐或其他已有音频。',
  voice: '在安静处自然讲话 10–20 秒，避免音乐和其他人声。',
  work: '选择最终视频，并关联本次实际用到的素材和灵感。',
}
function Recorder({ add, active }: { add: (file: File) => void; active: (busy: boolean) => void }) {
  const [error, setError] = useState('')
  const [seconds, setTime] = useState(0)
  const [recording, setRecording] = useState(false)
  const [pending, setPending] = useState(false)
  const recorder = useRef<MediaRecorder | null>(null)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      recorder.current?.stream.getTracks().forEach((t) => t.stop())
    }
  }, [])
  useEffect(() => {
    if (!recording) return
    const start = Date.now()
    const timer = setInterval(() => setTime(Math.floor((Date.now() - start) / 1000)), 300)
    return () => clearInterval(timer)
  }, [recording])
  async function record() {
    if (recording) {
      recorder.current?.stop()
      return
    }
    setError('')
    setPending(true)
    let stream: MediaStream | undefined
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      if (!alive.current) {
        stream.getTracks().forEach((t) => t.stop())
        return
      }
      const type = ['audio/mp4', 'audio/webm;codecs=opus', 'audio/ogg;codecs=opus'].find((m) =>
        MediaRecorder.isTypeSupported(m),
      )
      const rec = new MediaRecorder(stream, type ? { mimeType: type } : undefined)
      recorder.current = rec
      const chunks: Blob[] = []
      rec.ondataavailable = (e) => {
        if (e.data.size) chunks.push(e.data)
      }
      rec.onerror = () => setError('录音中断，请重录或选择录音文件。')
      rec.onstop = () => {
        rec.stream.getTracks().forEach((t) => t.stop())
        if (!alive.current) return
        setRecording(false)
        active(false)
        const format = rec.mimeType || chunks[0]?.type || 'audio/webm'
        const ext = format.includes('mp4') ? 'm4a' : format.includes('ogg') ? 'ogg' : 'webm'
        if (chunks.length)
          add(new File(chunks, ['人声录音', Date.now()].join('-') + '.' + ext, { type: format }))
        else setError('没有录到声音，请重试。')
      }
      rec.start()
      setTime(0)
      setRecording(true)
      active(true)
    } catch {
      stream?.getTracks().forEach((t) => t.stop())
      setError('暂时无法录音。请开启麦克风权限，或使用手机录音后上传文件。')
    } finally {
      setPending(false)
    }
  }
  return (
    <>
      <button
        type="button"
        disabled={pending}
        className={'record ' + (recording ? 'live' : '')}
        onClick={record}
      >
        {recording ? (
          <>
            <Square size={17} fill="currentColor" />
            {duration(seconds)}　结束录音
          </>
        ) : (
          <>
            <Mic size={20} />
            {pending ? '等待麦克风权限…' : '开始录音'}
          </>
        )}
      </button>
      <ErrorLine error={error} />
    </>
  )
}

type Choice = Item & Source
function uses(item: Item): Usage[] {
  if (item.restricted || item.preview_only || item.kind === 'work') return []
  if (isNote(item.kind)) return ['灵感']
  if (item.consent === 'reference') return []
  const result: Usage[] =
    item.kind === 'image'
      ? ['画面']
      : item.kind === 'video'
        ? ['画面', '原声']
        : item.kind === 'voice'
          ? ['原声']
          : ['配乐', '原声']
  if (item.consent === 'synthesis') {
    if (['image', 'video'].includes(item.kind)) result.push('形象合成')
    if (item.kind !== 'image') result.push('声音复刻')
  }
  return result
}

function SourcePicker({ items, onChange }: { items: Choice[]; onChange: (items: Choice[]) => void }) {
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const [expanded, setExpanded] = useState(!items.length)
  const term = useDelayed(q)
  const [kind, setKind] = useState('media')
  const { data, busy, error, retry } = useLoad<Page<Item>>(
    '/items' + params({ q: term, kind, page, limit: 6 }),
  )
  return (
    <div className="stack compact picker">
      <div className="between">
        <b>关联来源 {items.length > 0 ? '· ' + items.length : ''}</b>
        <button className="link inline" type="button" onClick={() => setExpanded(!expanded)}>
          {expanded ? (
            '收起选择'
          ) : (
            <>
              <Plus size={16} />
              添加来源
            </>
          )}
        </button>
      </div>
      {items.map((s, index) => (
        <div key={s.id + '-' + index} className="source-item">
          <div className="min0">
            <b>
              {s.owner_name} · {s.title}
            </b>
            <small>
              {s.code} · {labels[s.kind]}
            </small>
          </div>
          <select
            aria-label={'用途 ' + s.code}
            value={s.usage}
            onChange={(e) =>
              onChange(items.map((it, i) => (i === index ? { ...it, usage: e.target.value as Usage } : it)))
            }
          >
            {Array.from(new Set([s.usage, ...uses(s)])).map((u) => (
              <option
                key={u}
                disabled={
                  !uses(s).includes(u) || items.some((x, i) => i !== index && x.id === s.id && x.usage === u)
                }
              >
                {u}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="plain"
            aria-label={'移除 ' + s.code}
            onClick={() => onChange(items.filter((_, i) => i !== index))}
          >
            <X size={18} />
          </button>
        </div>
      ))}
      {expanded && (
        <div className="picker-box">
          <div className="row">
            <select
              aria-label="来源分类"
              onChange={(e) => {
                setKind(e.target.value)
                setPage(1)
              }}
              value={kind}
            >
              <option value="media">素材</option>
              <option value="inspiration">灵感</option>
            </select>
            <SearchBox
              text={q}
              onChange={(t) => {
                setQ(t)
                setPage(1)
              }}
              placeholder="搜员工、标题、编号"
            />
          </div>
          {error ? (
            <ErrorLine error={error} retry={retry} />
          ) : busy ? (
            <Spinner />
          ) : !data?.items.length ? (
            <p className="hint">没有找到可选内容</p>
          ) : (
            data.items.map((it) => {
              const allowed = uses(it)
              const usage = allowed.find((u) => !items.some((i) => i.id === it.id && i.usage === u))
              const added = items.some((i) => i.id === it.id)
              return (
                <button
                  type="button"
                  className="pick-item"
                  key={it.id}
                  disabled={!usage}
                  onClick={() => usage && onChange([...items, { ...it, usage }])}
                >
                  <Thumb item={it} />
                  <span className="min0">
                    <b>
                      {it.owner_name} · {it.title}
                    </b>
                    <small>
                      {it.preview_only ? it.source_code || it.code : it.code} ·{' '}
                      {it.preview_only
                        ? '小捷同步，仅供查看'
                        : it.withdrawn
                          ? '已下架'
                          : isNote(it.kind)
                            ? labels[it.kind]
                            : it.restricted
                              ? '已停用'
                              : terms[it.consent]}
                    </small>
                  </span>
                  {usage ? (
                    <span className="inline link">
                      <Plus size={16} />
                      {added ? '再关联' : '添加'}
                    </span>
                  ) : added ? (
                    <Check size={18} />
                  ) : (
                    <small>不可用</small>
                  )}
                </button>
              )
            })
          )}
          {!!data && data.total > data.limit && (
            <div className="between pagination">
              <button
                type="button"
                className="plain"
                disabled={page <= 1}
                aria-label="上一页"
                onClick={() => setPage(page - 1)}
              >
                <ChevronLeft />
              </button>
              <small>
                {page} / {Math.ceil(data.total / data.limit)}
              </small>
              <button
                type="button"
                className="plain"
                disabled={page * data.limit >= data.total}
                aria-label="下一页"
                onClick={() => setPage(page + 1)}
              >
                <ChevronRight />
              </button>
            </div>
          )}
          <small>同一素材可分别关联多种用途。仅供参考的文件不能加入成片。</small>
        </div>
      )}
    </div>
  )
}
export function WorkFields({
  initial,
  onSources,
}: {
  initial?: Detail
  onSources: (sources: Source[]) => void
}) {
  const [choices, setChoices] = useState<Linked[]>(initial?.sources || [])
  return (
    <>
      <label className="field">
        成片标题
        <input
          name="title"
          required
          maxLength={120}
          defaultValue={initial?.title}
          placeholder="如 夏日空调选购指南"
        />
      </label>
      <SourcePicker
        items={choices}
        onChange={(v) => {
          setChoices(v)
          onSources(v.map(({ id, usage }) => ({ id, usage })))
        }}
      />
      <label className="field">
        作品说明
        <textarea
          name="body"
          rows={2}
          maxLength={5000}
          defaultValue={initial?.body}
          placeholder="选填，可记录脚本、版本或制作方式"
        />
      </label>
      <label className="field">
        发布链接
        <input
          type="text"
          name="url"
          maxLength={2048}
          defaultValue={initial?.url}
          placeholder="选填，粘贴外部视频链接"
        />
      </label>
      <label className="field">
        外部累计播放量
        <input
          type="number"
          inputMode="numeric"
          name="external"
          min={0}
          max={100000000000000}
          defaultValue={initial?.external_views ?? ''}
          placeholder="选填，未知请留空"
        />
      </label>
    </>
  )
}
export function workValues(form: HTMLFormElement, sources: Source[]) {
  const f = new FormData(form)
  const str = (key: string) => String(f.get(key) || '').trim()
  if (!sources.length) throw new Error('请至少添加一个实际用过的来源')
  return {
    title: str('title'),
    body: str('body'),
    url: str('url'),
    external_views: str('external') ? Number(str('external')) : null,
    sources,
  }
}

function Note({ kind, close }: { kind: 'idea' | 'douyin'; close: () => void }) {
  const { refresh, open } = useApp()
  const idea = kind === 'idea'
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [result, set] = useState<Detail>()
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    setBusy(true)
    setErr('')
    try {
      const values = Object.fromEntries(new FormData(e.currentTarget))
      const r = await api<Detail>('/notes', 'POST', { ...values, kind })
      set(r)
      refresh()
    } catch (e) {
      setErr(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Sheet title={idea ? '写创意' : '推荐抖音视频'} close={close} busy={busy}>
      {result ? (
        <Success
          title={idea ? '创意已提交' : '推荐已提交'}
          items={[result]}
          close={close}
          view={() => open(result.id)}
        />
      ) : (
        <form onSubmit={submit} className="dialog-form">
          <div className="sheet-body stack">
            <div className="intro">
              <IconBox kind={kind} />
              <p>
                {idea
                  ? '记录一个选题、拍法或开场白。'
                  : '在抖音视频里点「分享」→「复制链接」，把复制的整段文字粘贴到下方。'}
              </p>
            </div>
            {!idea && (
              <label className="field">
                抖音分享链接
                <textarea
                  name="url"
                  rows={4}
                  required
                  maxLength={5000}
                  placeholder="粘贴抖音链接或分享原文，系统会提取网址"
                />
              </label>
            )}
            <label className="field">
              标题（选填）
              <input
                name="title"
                maxLength={120}
                placeholder={idea ? '如 冰箱选购的三个误区' : '用一句话概括这条视频'}
              />
            </label>
            <label className="field">
              {idea ? '你的创意' : '推荐理由（选填）'}
              <textarea
                name="body"
                required={idea}
                maxLength={5000}
                rows={idea ? 6 : 3}
                placeholder={idea ? '想拍什么？哪一句话、哪个镜头最打动你？' : '有什么值得借鉴的地方？'}
              />
            </label>
          </div>
          <footer>
            <ErrorLine error={err} />
            <button className="primary" disabled={busy}>
              {busy ? '正在提交…' : idea ? '提交创意' : '提交推荐'}
            </button>
          </footer>
        </form>
      )}
    </Sheet>
  )
}
function Success({
  title,
  items,
  view,
  close,
}: {
  title: string
  items: Detail[]
  view: () => void
  close: () => void
}) {
  return (
    <div className="sheet-body success-page" role="status">
      <CheckCircle2 size={53} className="success" />
      <h2>{title}</h2>
      <p>{items.length === 1 ? items[0].title : '共 ' + items.length + ' 份素材'}</p>
      <span className="ids">{items.map((i) => i.code).join(' · ')}</span>
      <button className="primary" onClick={close}>
        完成
      </button>
      {items.length === 1 && (
        <button className="link" onClick={view}>
          查看详情
        </button>
      )}
    </div>
  )
}
type FileState = { file: File; percent: number; result?: Detail; error?: string }
function FilePreview({ entry, kind, remove }: { entry: FileState; kind: Kind; remove?: () => void }) {
  const [url, setUrl] = useState('')
  useEffect(() => {
    const u = URL.createObjectURL(entry.file)
    setUrl(u)
    return () => URL.revokeObjectURL(u)
  }, [entry.file])
  return (
    <div className="upload-entry">
      <div className="row">
        {kind === 'image' ? (
          <img src={url || undefined} alt="" className="local-preview" />
        ) : (
          <IconBox kind={kind} />
        )}
        <div className="min0 grow">
          <b>{entry.file.name}</b>
          <small>
            {weight(entry.file.size)}
            {entry.result
              ? ' · 已上传 ' + entry.result.code
              : entry.percent
                ? ' · ' + (entry.percent === 99 ? '正在校验' : entry.percent + '%')
                : ''}
          </small>
        </div>
        {entry.result ? (
          <Check size={20} className="success" />
        ) : (
          remove && (
            <button type="button" className="plain" onClick={remove} aria-label="移除文件">
              <Trash2 size={18} />
            </button>
          )
        )}
      </div>
      {entry.percent > 0 && !entry.result && <progress max={100} value={entry.percent} />}
      {url && !entry.result && (kind === 'voice' || kind === 'audio') && (
        <audio src={url} preload="metadata" controls />
      )}
      {url && !entry.result && (kind === 'video' || kind === 'work') && (
        <video className="upload-video" src={url} preload="metadata" playsInline controls />
      )}
      <ErrorLine error={entry.error || ''} />
    </div>
  )
}
export default function Upload({ kind, close }: { kind: Kind; close: () => void }) {
  if (kind === 'idea' || kind === 'douyin') return <Note kind={kind} close={close} />
  return <Files kind={kind} close={close} />
}
function Files({ kind, close }: { kind: keyof typeof accept; close: () => void }) {
  const { user, refresh, open } = useApp()
  const work = kind === 'work'
  const [list, setList] = useState<FileState[]>([])
  const [consent, setConsent] = useState<Consent | ''>('')
  const [busy, setBusy] = useState(false)
  const [recording, setRecording] = useState(false)
  const [error, setError] = useState('')
  const [results, setResults] = useState<Detail[]>([])
  const [sources, setSources] = useState<Source[]>([])
  const choose = useRef<HTMLInputElement>(null)
  const capture = useRef<HTMLInputElement>(null)
  const prompt = kind === 'image' ? '拍照' : kind === 'video' ? '拍视频' : ''
  const add = (files: File[]) => {
    if (!files.length) return
    setError('')
    setConsent('')
    const batch = files.map((file) => ({ file, percent: 0 }))
    setList((old) => (work ? batch.slice(0, 1) : [...old, ...batch]))
  }
  const patch = (index: number, change: Partial<FileState>) =>
    setList((old) => old.map((v, i) => (i === index ? { ...v, ...change } : v)))
  useEffect(() => {
    if (!busy && !recording) return
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = true
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [busy, recording])
  async function send(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = e.currentTarget
    if (busy) return
    if (!list.length) {
      setError('请先选择要上传的文件')
      return
    }
    if (!work && !consent) {
      setError('请选择素材的使用范围')
      return
    }
    setError('')
    try {
      const meta = work
        ? workValues(form, sources)
        : { title: String(new FormData(form).get('title') || ''), consent: consent as Consent }
      setBusy(true)
      const saved: Detail[] = []
      for (let i = 0; i < list.length; i++) {
        const entry = list[i]
        if (entry.result) {
          saved.push(entry.result)
          continue
        }
        patch(i, { error: '' })
        try {
          const result = await upload(entry.file, user.id, { ...meta, kind }, (percent) =>
            patch(i, { percent }),
          )
          patch(i, { result })
          saved.push(result)
        } catch (e) {
          patch(i, { error: errorText(e) })
        }
      }
      if (saved.length) refresh()
      if (saved.length === list.length) setResults(saved)
      else
        setError('有 ' + (list.length - saved.length) + ' 项未成功，请检查文件后重试。已上传的不会重复提交。')
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Sheet
      title={work ? '上传成片' : kind === 'voice' ? '录制或上传人声' : '上传' + labels[kind]}
      close={close}
      busy={busy || recording}
    >
      {results.length ? (
        <Success
          title={work ? '成片已保存' : '已上传'}
          items={results}
          view={() => open(results[0].id)}
          close={close}
        />
      ) : (
        <form className="dialog-form" onSubmit={send}>
          <div className="sheet-body stack">
            <p className="muted">{helper[kind]}</p>
            <input
              ref={choose}
              type="file"
              hidden
              multiple={!work}
              accept={accept[kind]}
              onChange={(e) => {
                add(Array.from(e.target.files || []))
                e.target.value = ''
              }}
            />
            {prompt && (
              <input
                ref={capture}
                type="file"
                hidden
                capture="environment"
                accept={kind === 'image' ? 'image/*' : 'video/*'}
                onChange={(e) => {
                  add(Array.from(e.target.files || []))
                  e.target.value = ''
                }}
              />
            )}
            {!busy && (
              <div className="choose-row">
                {kind === 'voice' && <Recorder add={(f) => add([f])} active={setRecording} />}
                {prompt && (
                  <button type="button" className="secondary" onClick={() => capture.current?.click()}>
                    <Camera size={19} />
                    {prompt}
                  </button>
                )}
                {!recording && (
                  <button type="button" className="secondary" onClick={() => choose.current?.click()}>
                    <FolderOpen size={19} />
                    {list.length ? (work ? '更换视频' : '继续添加') : prompt ? '从相册选' : '选择文件'}
                  </button>
                )}
              </div>
            )}
            {!list.length && !recording && kind === 'voice' && (
              <div className="sample">
                <b>可以照着读</b>
                <p>
                  大家好，我是方育电器的门店顾问。选家电，既要看功能，也要看家里的实际空间。今天就跟大家分享几个挑选小技巧。
                </p>
              </div>
            )}
            {!!list.length && (
              <div className="file-list">
                {list.map((entry, i) => (
                  <FilePreview
                    key={i}
                    entry={entry}
                    kind={kind}
                    remove={
                      busy
                        ? undefined
                        : () => {
                            setList((o) => o.filter((_, j) => j !== i))
                            setError('')
                          }
                    }
                  />
                ))}
              </div>
            )}
            <fieldset disabled={busy} className="stack upload-fields">
              {work ? (
                <WorkFields onSources={setSources} />
              ) : (
                !!list.length && (
                  <>
                    {list.length === 1 && (
                      <label className="field">
                        标题（选填）
                        <input name="title" maxLength={120} placeholder="留空使用文件名" />
                      </label>
                    )}
                    <Scope value={consent} onChange={setConsent} />
                    {consent === 'synthesis' && (
                      <label className="checkline">
                        <input type="checkbox" required />
                        我确认是本人资料，同意方育将我的形象或声音用于数字人营销视频，可在素材详情中撤回。
                      </label>
                    )}
                  </>
                )
              )}
            </fieldset>
            <small className="hint">
              {busy
                ? '请保持页面打开。网络中断后可重新选择同一文件续传。'
                : '单个文件最大 2 GB。素材将由本站自动识别，供团队检索。请避开顾客隐私，只提交有权使用的内容。'}
            </small>
          </div>
          {(list.length > 0 || work) && (
            <footer>
              <ErrorLine error={error} />
              <button className="primary" type="submit" disabled={busy || recording}>
                {busy ? (
                  <>
                    <LoaderCircle className="spin" size={18} />
                    上传中 · {list.filter((i) => i.result).length}/{list.length}
                  </>
                ) : list.some((e) => e.error) ? (
                  <>
                    <RotateCcw size={18} />
                    重试未完成项
                  </>
                ) : (
                  <>
                    <FileUp size={19} />
                    {work
                      ? '保存成片与关联'
                      : '确认上传' + (list.length > 1 ? ' ' + list.length + ' 项' : '')}
                  </>
                )}
              </button>
            </footer>
          )}
        </form>
      )}
    </Sheet>
  )
}
