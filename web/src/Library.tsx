import { ManagementLinks } from './Insights'
import { useEffect, useState } from 'react'
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Clapperboard,
  FileVideo,
  Inbox,
  Layers3,
  Lightbulb,
  Plus,
  ExternalLink,
  RefreshCw,
  Search,
  UsersRound,
  Video,
} from 'lucide-react'
import {
  intl,
  labels,
  params,
  type Filter,
  type Item,
  type Kind,
  type Page,
  type Person,
  type Stats,
} from './api'
import { synced } from './site'
import {
  Avatar,
  Empty,
  EntryRow,
  ErrorLine,
  IconBox,
  SearchBox,
  Sheet,
  Spinner,
  useApp,
  useDelayed,
  useLoad,
} from './ui'

const types: Kind[] = ['image', 'video', 'voice', 'audio']
const descriptions: Partial<Record<Kind, string>> = {
  image: '拍照或选图',
  video: '拍摄或选视频',
  voice: '录音或选文件',
  audio: '音乐、环境声',
}
export function Choices() {
  const { create } = useApp()
  return (
    <>
      <div className="tile-grid">
        {types.map((k) => (
          <button type="button" key={k} className={'tile ' + k} onClick={() => create(k)}>
            <IconBox kind={k} />
            <div>
              <b>{k === 'voice' ? '录制人声' : '上传' + labels[k]}</b>
              <p>{descriptions[k]}</p>
            </div>
            <ChevronRight size={18} />
          </button>
        ))}
      </div>
      <div className="idea-line">
        {(['idea', 'douyin'] as const).map((kind) => (
          <button key={kind} onClick={() => create(kind)} className="inline">
            <IconBox kind={kind} />
            <b>{kind === 'idea' ? '写创意' : '推荐抖音视频'}</b>
            <ChevronRight size={18} />
          </button>
        ))}
      </div>
    </>
  )
}
function Summary() {
  const { version } = useApp()
  const { data, error, retry } = useLoad<Stats>('/stats', version)
  if (error) return <ErrorLine error={error} retry={retry} />
  if (!data) return <Spinner />
  return (
    <div className="kpis">
      <button type="button" onClick={() => (location.hash = 'library/media')}>
        <span>
          <Layers3 />
          素材
        </span>
        <b>{intl(data.media)}</b>
        <small>共 {data.employees} 名员工</small>
      </button>
      <button type="button" onClick={() => (location.hash = 'library/inspiration')}>
        <span>
          <Lightbulb />
          灵感
        </span>
        <b>{intl(data.idea + data.douyin)}</b>
        <small>
          {data.idea} 条创意 · {data.douyin} 条推荐
        </small>
      </button>
      <button type="button" onClick={() => (location.hash = 'works')}>
        <span>
          <Clapperboard />
          成片
        </span>
        <b>{intl(data.work)}</b>
        <small>查看关联来源</small>
      </button>
      <button type="button" onClick={() => (location.hash = 'works')}>
        <span>
          <Video />
          站内播放
        </span>
        <b>{intl(data.views)}</b>
        <small>外部 {data.external_count ? intl(data.external_views) + ' 次' : '暂无回填'}</small>
      </button>
    </div>
  )
}

function useEntries(path: string) {
  const { version } = useApp()
  const result = useLoad<Page<Item>>(path, version)
  const { data, busy, error, retry } = result
  useEffect(() => {
    if (busy || error || !data?.items.some((i) => i.preview_status === 'pending')) return
    const t = setTimeout(retry, 5000)
    return () => clearTimeout(t)
  }, [data, busy, error])
  return result
}

function SourceUpload() {
  const { site } = useApp()
  if (!site.source_url) return <span className="muted">请在小捷上传素材</span>
  return (
    <a className="primary" href={site.source_url + '#home'} target="_blank" rel="noopener noreferrer">
      <ExternalLink size={18} />
      到小捷上传
    </a>
  )
}

export function Home() {
  const { user, create } = useApp()
  const admin = user.role === 'admin'
  const fromSource = synced(user)
  const { data, error, busy, retry } = useEntries('/items?kind=submissions&limit=6')
  return (
    <div className="page">
      <div className="titlebar">
        <div>
          <h1>{admin ? '工作台' : '你好，' + user.name}</h1>
          <p>
            {admin
              ? '团队素材与作品动态'
              : user.source_admin
                ? '这里可查看小捷同步的国内投稿。请到小捷修改内容。'
                : fromSource
                  ? '这里显示你在小捷提交的内容。新投稿需要一点时间才能同步。'
                  : user.department
                    ? user.department + ' · 选择下面的入口开始上传'
                    : '选择下面的入口开始上传'}
          </p>
        </div>
        {admin && (
          <button className="primary" onClick={() => create('work')}>
            <Plus size={19} />
            上传成片
          </button>
        )}
      </div>
      {admin && <Summary />}
      {admin && <ManagementLinks />}
      {fromSource ? (
        <section className="panel between wrap">
          <SourceUpload />
          <button className="link inline" onClick={retry} disabled={busy}>
            <RefreshCw size={16} /> 刷新提交
          </button>
        </section>
      ) : (
        <section className="panel upload-hub">
          <div className="section-head">
            <h2>上传素材</h2>
            <span className="subtle">单个文件最多 2 GB</span>
          </div>
          <Choices />
        </section>
      )}
      <section className="panel">
        <div className="section-head">
          <h2>{admin ? '团队最新提交' : user.source_admin ? '国内最新投稿' : '我的最近提交'}</h2>
          <a className="link inline" href="#library">
            查看全部
            <ChevronRight size={16} />
          </a>
        </div>
        {error ? (
          <ErrorLine error={error} retry={retry} />
        ) : busy && !data ? (
          <Spinner />
        ) : data?.items.length ? (
          <div className="entries">
            {data.items.map((it) => (
              <EntryRow key={it.id} item={it} />
            ))}
          </div>
        ) : (
          <Empty
            title="还没有提交记录"
            desc={
              admin ? '团队成员上传的素材和灵感会显示在这里。' : '上传成功后，可在这里查看文件和使用情况。'
            }
          />
        )}
      </section>
    </div>
  )
}

function Pager({
  page,
  total,
  limit,
  onChange,
}: {
  page: number
  total: number
  limit: number
  onChange: (n: number) => void
}) {
  return total > limit ? (
    <div className="between pagination">
      <button className="secondary small" disabled={page === 1} onClick={() => onChange(page - 1)}>
        <ChevronLeft size={16} />
        上一页
      </button>
      <span>
        {page} / {Math.ceil(total / limit)}
      </span>
      <button className="secondary small" disabled={page * limit >= total} onClick={() => onChange(page + 1)}>
        下一页
        <ChevronRight size={16} />
      </button>
    </div>
  ) : null
}
export function Library({
  works = false,
  initial = 'all',
  query = '',
  person,
}: {
  works?: boolean
  initial?: Filter
  query?: string
  person?: Person
}) {
  const { user, site, create } = useApp()
  const admin = user.role === 'admin'
  const fromSource = synced(user)
  const [filter, setFilter] = useState<Filter>(works ? 'work' : initial)
  const [q, setQ] = useState(query)
  const [page, setPage] = useState(1)
  const search = useDelayed(q)
  const [adding, add] = useState(false)
  const kind = filter === 'all' && !person ? 'submissions' : filter
  const { data, busy, error, retry } = useEntries(
    '/items' + params({ kind, q: search, user_id: person?.id, limit: 20, page }),
  )
  const filters: Filter[] = person
    ? ['all', 'media', 'image', 'video', 'voice', 'audio', 'idea', 'douyin', 'work']
    : ['all', 'media', 'image', 'video', 'voice', 'audio', 'idea', 'douyin']
  const current = works || filter === 'work'
  const changeFilter = (f: Filter) => {
    setFilter(f)
    setPage(1)
  }
  const title = person
    ? person.name
    : works
      ? admin
        ? '成片库'
        : '相关成片'
      : admin
        ? '素材与灵感'
        : user.source_admin ? '国内投稿' : '我的提交'
  return (
    <div className="page">
      {person && (
        <a className="back inline" href="#team">
          <ArrowLeft size={18} />
          返回团队
        </a>
      )}
      <div className="titlebar">
        <div>
          <h1>{title}</h1>
          <p>
            {person
              ? [synced(person) && '小捷同步', person.department, person.username].filter(Boolean).join(' · ')
              : works
                ? admin
                  ? '查看播放数据，追溯每一份素材。'
                  : '在这里查看使用了你素材或灵感的作品。'
                : admin || user.source_admin
                  ? '按员工、编号、标题或识别内容查找。'
                  : '查看已上传的文件和已提交的灵感。'}
          </p>
        </div>
        {!person && !works && fromSource && <SourceUpload />}
        {!person && !fromSource && (!works || admin) && (
          <button className="primary" onClick={() => (works ? create('work') : add(true))}>
            <Plus size={19} />
            {works ? '上传成片' : '新建'}
          </button>
        )}
      </div>
      {works && admin && <WorkStats />}
      <section className="panel library">
        <SearchBox
          text={q}
          onChange={(value) => {
            setQ(value)
            setPage(1)
          }}
          placeholder={works ? '搜索成片、人员或素材编号' : '搜标题、人员、编号或识别内容'}
        />
        {!works && (
          <div className="filters">
            {filters.map((f) => (
              <button key={f} aria-pressed={f === filter} onClick={() => changeFilter(f)}>
                {labels[f]}
              </button>
            ))}
            {filter === 'inspiration' && <button aria-pressed="true">灵感</button>}
          </div>
        )}
        <div className="count">
          <span>共 {data?.total ?? '–'} 项</span>
          {busy && data && <small>更新中…</small>}
          {site.site === 'management' && !busy && (
            <button className="link inline" onClick={retry}>
              <RefreshCw size={15} /> 刷新
            </button>
          )}
        </div>
        {error ? (
          <ErrorLine error={error} retry={retry} />
        ) : busy && !data ? (
          <Spinner />
        ) : !data?.items.length ? (
          <Empty
            icon={q ? Search : current ? FileVideo : Inbox}
            title={q ? '未找到匹配内容' : current ? '还没有成片' : '暂无相关内容'}
            desc={
              q
                ? '可以换个关键词或缩短搜索词。'
                : current
                  ? '作品关联来源后会出现在这里。'
                  : '换一个分类试试。'
            }
          />
        ) : (
          <div className="entries">
            {data.items.map((it) => (
              <EntryRow key={it.id} item={it} />
            ))}
          </div>
        )}
        {data && (
          <Pager
            {...data}
            onChange={(n) => {
              setPage(n)
              window.scrollTo(0, 0)
            }}
          />
        )}
      </section>
      {adding && !fromSource && (
        <Sheet title="选择提交类型" close={() => add(false)}>
          <div
            className="sheet-body"
            onClick={(e) => {
              if ((e.target as Element).closest('button')) add(false)
            }}
          >
            <Choices />
          </div>
        </Sheet>
      )}
    </div>
  )
}

function WorkStats() {
  const { version } = useApp()
  const { data } = useLoad<Stats>('/stats', version)
  if (!data) return null
  return (
    <div className="work-metrics">
      <div>
        <span>成片</span>
        <b>{intl(data.work)}</b>
      </div>
      <div>
        <span>站内播放</span>
        <b>{intl(data.views)}</b>
      </div>
      <div>
        <span>外部播放</span>
        <b>{data.external_count ? intl(data.external_views) : '—'}</b>
      </div>
    </div>
  )
}

export function Team({ manage }: { manage: (p: Person) => void }) {
  const { version, profile, site } = useApp()
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const search = useDelayed(q)
  const { data, busy, error, retry } = useLoad<Page<Person>>(
    '/users' + params({ q: search, page, limit: 20 }),
    version,
  )
  return (
    <div className="page">
      <div className="titlebar">
        <div>
          <h1>团队成员</h1>
          <p>选择成员，查看上传记录和关联成片。</p>
        </div>
        {site.site === 'management' ? (
          <button className="secondary" onClick={retry} disabled={busy}>
            <RefreshCw size={18} />
            刷新成员
          </button>
        ) : (
          <a className="secondary" href="#account/invite">
            <UsersRound size={18} />
            邀请员工
          </a>
        )}
      </div>
      <section className="panel library">
        <SearchBox
          text={q}
          onChange={(v) => {
            setQ(v)
            setPage(1)
          }}
          placeholder="搜索姓名、账号或门店"
        />
        <div className="count">共 {data?.total ?? '–'} 个账号</div>
        {error ? (
          <ErrorLine error={error} retry={retry} />
        ) : !data && busy ? (
          <Spinner />
        ) : !data?.items.length ? (
          <Empty title="未找到成员" />
        ) : (
          data.items.map((p) => (
            <div className={'person' + (!p.active ? ' disabled' : '')} key={p.id}>
              <button className="person-profile" onClick={() => profile(p)}>
                <Avatar person={p} />
                <div className="grow min0">
                  <div className="person-title">
                    <b>{p.name}</b>
                    {p.role === 'admin' && <span className="tag">管理员</span>}
                    {synced(p) && <span className="tag">小捷同步</span>}
                    {!p.active && <span className="tag warn">已停用</span>}
                  </div>
                  <p>
                    {p.username}
                    {p.department && ' · ' + p.department}
                  </p>
                  <div className="unit-stats">
                    <span>素材 {p.counts!.media}</span>
                    <span>创意 {p.counts!.idea}</span>
                    <span>推荐 {p.counts!.douyin}</span>
                    <span>成片 {p.counts!.work}</span>
                  </div>
                </div>
                <ChevronRight size={18} />
              </button>
              {p.role === 'employee' && (
                <button className="link inline" onClick={() => manage(p)}>
                  管理
                </button>
              )}
            </div>
          ))
        )}
        {data && (
          <Pager
            {...data}
            onChange={(n) => {
              setPage(n)
              window.scrollTo(0, 0)
            }}
          />
        )}
      </section>
    </div>
  )
}
