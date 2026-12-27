import { useEffect, useRef, useState, type FormEvent } from 'react'
import {
  ArrowDownToLine,
  ChevronRight,
  ExternalLink,
  FilePenLine,
  GitFork,
  ShieldCheck,
  Sparkles,
} from 'lucide-react'
import {
  api,
  duration,
  errorText,
  fileUrl,
  intl,
  isNote,
  labels,
  terms,
  weight,
  when,
  type Consent,
  type Detail,
  type Linked,
  type Source,
} from './api'
import { Copy, ErrorLine, Scope, Sheet, Spinner, Thumb, useApp, useLoad } from './ui'
import { WorkFields, workValues } from './Upload'
import { sourceItem, synced } from './site'

function Relation({ root, links }: { root: Detail; links: Linked[] }) {
  const { open } = useApp()
  const work = root.kind === 'work'
  return (
    <section className="block">
      <div className="between">
        <h3 className="inline">
          <GitFork size={18} />
          {work ? '制作来源' : '关联成片'}
        </h3>
        <small>{work ? '关联 ' + links.length + ' 项' : root.work_count + ' 条'}</small>
      </div>
      {links.length ? (
        <div className="relation">
          <div className="node">
            <b>{root.title}</b>
            <span>
              {root.source_code || root.code} · {work ? '成片' : root.owner_name}
            </span>
          </div>
          <div className="branches">
            {links.map((it) => (
              <div key={it.id + it.usage} className="branch">
                <button className="edge" type="button" onClick={() => open(it.id)}>
                  <Thumb item={it} />
                  <div className="min0 grow">
                    <div className="inline line-head">
                      <b>{work ? it.owner_name : it.title}</b>
                      <span className="tag">{it.usage}</span>
                    </div>
                    <p>
                      {it.source_code || it.code} · {work ? it.title : '站内播放 ' + intl(it.views) + ' 次'}
                    </p>
                  </div>
                  <ChevronRight size={17} />
                </button>
              </div>
            ))}
          </div>
        </div>
      ) : (
        <p className="muted">暂未关联成片</p>
      )}
    </section>
  )
}

function Edit({ item, save, close }: { item: Detail; save: () => void; close: () => void }) {
  const [sources, setSources] = useState<Source[]>(
    item.sources?.map((s) => ({ id: s.id, usage: s.usage })) || [],
  )
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const work = item.kind === 'work'
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = e.currentTarget
    try {
      const current = work ? workValues(form, sources) : Object.fromEntries(new FormData(form))
      const original: Record<string, unknown> = {
        ...item,
        sources: item.sources.map(({ id, usage }) => ({ id, usage })),
      }
      // An independent Codex session may have corrected unrelated fields since this form opened.
      const changes = Object.fromEntries(
        Object.entries(current).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(original[k])),
      )
      if (!Object.keys(changes).length) {
        close()
        return
      }
      setBusy(true)
      await api('/items/' + item.id, 'PATCH', changes)
      save()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Sheet title={work ? '编辑成片与来源' : '编辑' + labels[item.kind]} close={close} busy={busy}>
      <form className="dialog-form" onSubmit={submit}>
        <div className="sheet-body stack">
          {work ? (
            <WorkFields initial={item} onSources={setSources} />
          ) : (
            <>
              <label className="field">
                标题
                <input name="title" maxLength={120} defaultValue={item.title} required />
              </label>
              {item.kind === 'douyin' && (
                <label className="field">
                  抖音分享链接
                  <textarea name="url" rows={3} required defaultValue={item.url} maxLength={5000} />
                </label>
              )}
              <label className="field">
                {item.kind === 'idea' ? '创意内容' : '补充说明'}
                <textarea
                  name="body"
                  rows={4}
                  maxLength={5000}
                  defaultValue={item.body}
                  required={item.kind === 'idea'}
                />
              </label>
              <label className="field">
                搜索标签
                <input
                  name="tags"
                  maxLength={300}
                  defaultValue={item.tags}
                  placeholder="如 冰箱、开门、特写"
                />
              </label>
              {item.ai_status === 'ready' && (
                <label className="field">
                  修正识别内容
                  <textarea name="ai_text" rows={5} maxLength={4000} defaultValue={item.ai_text} />
                </label>
              )}
            </>
          )}
        </div>
        <footer>
          <ErrorLine error={error} />
          <button disabled={busy} className="primary">
            {busy ? '正在保存…' : '保存修改'}
          </button>
        </footer>
      </form>
    </Sheet>
  )
}

function ChangeConsent({ item, close, save }: { item: Detail; save: () => void; close: () => void }) {
  const [value, set] = useState<Consent>(item.consent)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    try {
      await api('/items/' + item.id, 'PATCH', { consent: value })
      save()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Sheet title="变更使用范围" busy={busy} close={close}>
      <form onSubmit={submit} className="dialog-form">
        <div className="sheet-body stack">
          <div className="intro">
            <Thumb item={item} />
            <p>{item.title}</p>
          </div>
          <Scope value={value} onChange={set} />
          {value === 'synthesis' && item.consent !== value && (
            <label className="checkline">
              <input required type="checkbox" />
              我确认是本人资料，同意方育将此素材用于数字人营销视频的形象或声音合成。
            </label>
          )}
          <p className="muted">
            收紧授权后，超出范围的关联成片将暂停站内播放和下载。已下载或发布的内容请联系负责人处理。
          </p>
        </div>
        <footer>
          <ErrorLine error={error} />
          <button disabled={busy || item.consent === value} className="primary">
            确认变更
          </button>
        </footer>
      </form>
    </Sheet>
  )
}

function Visibility({ item, save }: { item: Detail; save: () => void }) {
  const [confirm, setConfirm] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const action = item.withdrawn ? '恢复' : '下架'
  async function change() {
    setError('')
    setBusy(true)
    try {
      await api('/items/' + item.id + '/visibility', 'POST', { withdrawn: !item.withdrawn })
      save()
      setConfirm(false)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return confirm ? (
    <section className="block stack">
      <b>确认{action}「{item.title}」？</b>
      <p className="muted">
        {item.withdrawn
          ? '恢复后仍会检查账号状态和原有授权。已同步的内容也会更新到方育。'
          : '下架将暂停访问，保留原有记录。已同步到方育的内容也会下架。'}
      </p>
      <ErrorLine error={error} />
      <div className="row">
        <button type="button" className="secondary" disabled={busy} onClick={change}>
          确认{action}
        </button>
        <button type="button" className="link" disabled={busy} onClick={() => { setConfirm(false); setError('') }}>
          取消
        </button>
      </div>
    </section>
  ) : (
    <button type="button" className={item.withdrawn ? 'link' : 'link danger'} onClick={() => setConfirm(true)}>
      {action}
    </button>
  )
}

function Content({ item, save }: { item: Detail; save: () => void }) {
  const { user, site, notify, refresh } = useApp()
  const [editing, setEdit] = useState(false)
  const [rights, setRights] = useState(false)
  const [mediaError, setMediaError] = useState('')
  const [views, setViews] = useState(item.views)
  const played = useRef(false)
  const admin = user.role === 'admin'
  const work = item.kind === 'work',
    note = isNote(item.kind)
  const previewOnly = item.preview_only
  const canEdit = !previewOnly && !synced(user) && (admin || item.user_id === user.id)
  const canChangeConsent = canEdit && item.user_id === user.id
  const live = !item.restricted && !item.withdrawn
  const canDownload = !previewOnly && live && !note && (!work || admin)
  const finish = () => {
    setEdit(false)
    setRights(false)
    save()
  }
  async function play() {
    if (!work || previewOnly || played.current) return
    played.current = true
    try {
      const next = await api<{ views: number }>('/items/' + item.id + '/play', 'POST', {})
      setViews(next.views)
      refresh()
    } catch {
      played.current = false
      notify('播放统计未更新')
    }
  }
  const ready = item.preview_status === 'ready'
  return (
    <>
      <div className="sheet-body stack detail">
        {work && (
          <div className="counters">
            <div>
              <span>{previewOnly ? '小捷播放' : '站内播放'}</span>
              <b>{intl(views)}</b>
              <small>同一账号 30 分钟计一次</small>
            </div>
            <div>
              <span>外部累计播放</span>
              <b>{item.external_views === null ? '未回填' : intl(item.external_views)}</b>
              <small>{item.external_at ? '回填于 ' + when(item.external_at) : '由负责人或 Codex 回填'}</small>
            </div>
          </div>
        )}
        {!live ? (
          <div className="warning">
            {item.withdrawn
              ? previewOnly ? '此内容已在小捷下架。' : '此内容已下架，记录仍保留。'
              : '相关授权已变更或账号已停用，' + (previewOnly ? '预览已暂停。' : '站内播放与下载已暂停。')}
          </div>
        ) : (
          !note && (
            <div className={'viewer ' + item.kind} key={item.preview_status}>
              {item.kind === 'image' ? (
                <img
                  alt={item.title}
                  src={fileUrl(item)}
                  onError={() => setMediaError('此图片正在处理，请稍后再试')}
                />
              ) : item.kind === 'voice' || item.kind === 'audio' ? (
                <audio
                  src={fileUrl(item)}
                  controls
                  controlsList={previewOnly ? 'nodownload' : undefined}
                  preload="metadata"
                  onError={() => setMediaError('暂时无法播放该音频')}
                />
              ) : (
                <video
                  controls
                  controlsList={previewOnly ? 'nodownload' : undefined}
                  playsInline
                  preload="metadata"
                  onPlaying={play}
                  onError={() => setMediaError('暂时无法原位播放此格式')}
                  src={fileUrl(item)}
                  poster={item.poster ? fileUrl(item, 'poster') : undefined}
                />
              )}
            </div>
          )
        )}
        {live && !note && !ready && !previewOnly && (
          <p className="hint">
            {item.preview_status === 'failed'
              ? '预览转换失败，原件已保存。'
              : '原件已保存，正在生成手机预览…'}
          </p>
        )}
        {live && ready && mediaError && (
          <p className="hint">
            {mediaError}
            {canDownload ? '，可尝试下载原件。' : '。'}
          </p>
        )}
        <div className="titleblock">
          <div className="row wrap">
            <span className="tag">{labels[item.kind]}</span>
            {previewOnly && <span className="tag">{note ? '小捷同步' : '小捷预览'}</span>}
            {previewOnly && item.source_code && <span>小捷编号 {item.source_code}</span>}
            {(!previewOnly || item.code !== item.source_code) && (
              <span>
                {previewOnly && '本站编号 '}
                {item.code}
              </span>
            )}
            <span>
              {item.owner_name}
              {item.department ? ' · ' + item.department : ''}
            </span>
          </div>
          <h2>{item.title}</h2>
          <p>
            {when(item.created_at, true)}
            {item.size > 0 && (previewOnly ? ' · 原件 ' : ' · ') + weight(item.size)}
            {item.width > 0 && ' · ' + item.width + ' × ' + item.height}
            {item.duration > 0 && ' · ' + duration(item.duration)}
          </p>
        </div>
        {previewOnly && live && (
          <div className="share wrap">
            {site.source_url ? (
              <a
                href={sourceItem(site.source_url, item)}
                target="_blank"
                rel="noopener noreferrer"
                className="inline"
              >
                <ExternalLink size={17} />
                到小捷修改
              </a>
            ) : (
              <span>请在小捷按编号查找和修改</span>
            )}
            {item.source_code && <Copy value={item.source_code} text="复制编号" />}
          </div>
        )}
        {item.url && !item.withdrawn && (
          <div className="share">
            <a href={item.url} target="_blank" rel="noopener noreferrer" className="inline">
              <ExternalLink size={17} />
              {work ? '查看发布页' : '打开抖音视频'}
            </a>
            <Copy value={item.url} text="复制链接" />
          </div>
        )}
        {item.body && !item.withdrawn && <p className="body-copy">{item.body}</p>}
        {item.tags && (
          <div className="taglist">
            {item.tags
              .split(/[,，、\s]+/)
              .filter(Boolean)
              .map((t, i) => (
                <span className="tag" key={i}>
                  {t}
                </span>
              ))}
          </div>
        )}
        {!work && !note && (
          <section className="block">
            <div className="between">
              <span className="inline">
                <ShieldCheck size={18} />
                {terms[item.consent]}
              </span>
              {canChangeConsent && (
                <button type="button" className="link" onClick={() => setRights(true)}>
                  变更授权
                </button>
              )}
            </div>
            {!previewOnly && item.ai_status && item.ai_status !== 'none' && (
              <div className="ai">
                <div className="between">
                  <b className="inline">
                    <Sparkles size={16} />
                    智能识别
                  </b>
                  {item.ai_status === 'failed' && (
                    <button
                      className="link"
                      onClick={async () => {
                        try {
                          await api('/items/' + item.id + '/recognize', 'POST', {})
                          save()
                        } catch (e) {
                          notify(errorText(e))
                        }
                      }}
                    >
                      重试
                    </button>
                  )}
                </div>
                <p>
                  {item.ai_status === 'pending'
                    ? '已进入识别队列，可先离开此页。'
                    : item.ai_status === 'failed'
                      ? '未能完成识别，原文件已保存。'
                      : item.ai_text || '暂无识别结果'}
                </p>
                {item.ai_status === 'ready' && <small>识别结果供检索参考，可在编辑中修正。</small>}
              </div>
            )}
          </section>
        )}
        {(!previewOnly || (work ? item.sources : item.works)?.length > 0) && (
          <Relation root={item} links={work ? item.sources : item.works} />
        )}
        {site.site === 'source' && canEdit && <Visibility item={item} save={save} />}
      </div>
      {(canEdit || canDownload) && (
        <footer className="row">
          {canEdit && (
            <button type="button" className="secondary" onClick={() => setEdit(true)}>
              <FilePenLine size={18} />
              {work ? '编辑及回填' : '编辑'}
            </button>
          )}
          {canDownload && (
            <a className="primary grow" href={fileUrl(item, 'download')} download={item.filename}>
              <ArrowDownToLine size={18} />
              下载原件
            </a>
          )}
        </footer>
      )}
      {canEdit && editing && <Edit item={item} close={() => setEdit(false)} save={finish} />}
      {canChangeConsent && rights && (
        <ChangeConsent item={item} close={() => setRights(false)} save={finish} />
      )}
    </>
  )
}
export default function Details({ id, close, back }: { id: number; close: () => void; back?: () => void }) {
  const { refresh, notify } = useApp()
  const { data, error, retry } = useLoad<Detail>('/items/' + id)
  useEffect(() => {
    if (!data || (data.preview_status !== 'pending' && data.ai_status !== 'pending')) return
    const timer = setTimeout(retry, data.preview_status === 'pending' ? 2500 : 6000)
    return () => clearTimeout(timer)
  }, [data])
  return (
    <Sheet title={data ? labels[data.kind] + '详情' : '查看详情'} close={close} back={back} wide>
      {error ? (
        <div className="sheet-body">
          <ErrorLine error={error} retry={retry} />
        </div>
      ) : !data ? (
        <Spinner />
      ) : (
        <Content
          item={data}
          save={() => {
            retry()
            refresh()
            notify('修改已保存')
          }}
        />
      )}
    </Sheet>
  )
}
