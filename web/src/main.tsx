import './style.css'
import { DataBoard } from './Insights'
import BusinessReport from './BusinessReport'
import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  CheckCircle2,
  Clapperboard,
  FolderOpen,
  House,
  UserRound,
  UsersRound,
  UploadCloud,
} from 'lucide-react'
import { api, errorText, HttpError, type AuthResult, type Kind, type Person } from './api'
import { siteConfig, sourceCode, standalone, synced, type SiteConfig } from './site'
import { AppContext, Avatar, Brand, Spinner, ErrorLine, useLoad } from './ui'
import Auth from './Auth'
import Upload from './Upload'
import Details from './Details'
import { Account, ManageMember } from './Account'
import { Home, Team, Library } from './Library'

function RestoredMember({ id }: { id: string }) {
  const { data, error, retry } = useLoad<Person>('/users/' + id)
  if (error)
    return (
      <div className="page">
        <a className="link" href="#team">
          返回团队
        </a>
        <ErrorLine error={error} retry={retry} />
      </div>
    )
  return data ? <Library person={data} /> : <Spinner />
}

function Workspace({ user, site, ssoError, logout }: {
  user: Person
  site: SiteConfig
  ssoError: boolean
  logout: () => void
}) {
  const [version, setVersion] = useState(0)
  const [path, setPath] = useState(location.hash.slice(1))
  const [member, selectMember] = useState<Person>()
  const [manage, setManage] = useState<Person>()
  const [creating, create] = useState<Kind>()
  const [stack, setStack] = useState<number[]>([])
  const [msg, setMsg] = useState('')
  const timer = useRef<number>(0)
  const admin = user.role === 'admin'
  const fromSource = synced(user)
  const nav = [
    { id: 'home', label: admin ? '工作台' : fromSource ? '首页' : '上传', icon: admin || fromSource ? House : UploadCloud },
    { id: 'library', label: admin ? '素材库' : user.source_admin ? '国内投稿' : '我的提交', icon: FolderOpen },
    { id: 'works', label: admin ? '成片库' : '相关成片', icon: Clapperboard },
    ...(admin ? [{ id: 'team', label: '团队', icon: UsersRound }] : []),
    { id: 'account', label: '我的', icon: UserRound },
  ]
  const [page, arg] = path.split('/')
  const selected = nav.find((n) => n.id === page) || nav[0]
  function notify(message: string) {
    setMsg(message)
    clearTimeout(timer.current)
    timer.current = window.setTimeout(() => setMsg(''), 2800)
  }
  useEffect(() => {
    const onHash = () => {
      setPath(location.hash.slice(1))
      setStack([])
      create(undefined)
      setManage(undefined)
      window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  useEffect(() => {
    const label = admin && page === 'insights' ? '数据看板' :
      admin && page === 'analysis' ? 'AI 经营分析' : selected.label
    document.title = label + ' · 方育素材中心'
  }, [selected.label, admin, page])
  function open(id: number) {
    create(undefined)
    setStack((s) => [...s, id])
  }
  function profile(p: Person) {
    selectMember(p)
    location.hash = 'team/' + p.id
  }
  const filter = arg === 'media' || arg === 'inspiration' ? arg : 'all'
  const pageView =
    admin && page === 'insights' ? (
      <DataBoard path={path} />
    ) : admin && page === 'analysis' ? (
      <BusinessReport key={path} initialId={/^\d+$/.test(arg) ? Number(arg) : undefined} />
    ) : selected.id === 'library' ? (
      <Library key={path} initial={filter} query={sourceCode(arg)} />
    ) : selected.id === 'works' ? (
      <Library key={path} works query={sourceCode(arg)} />
    ) : selected.id === 'account' ? (
      <Account showInvite={arg === 'invite'} />
    ) : selected.id === 'team' ? (
      arg && /^\d+$/.test(arg) ? (
        member && String(member.id) === arg ? (
          <Library key={path} person={member} />
        ) : (
          <RestoredMember key={arg} id={arg} />
        )
      ) : (
        <Team manage={setManage} />
      )
    ) : (
      <Home />
    )
  return (
    <AppContext.Provider
      value={{
        user,
        site,
        version,
        refresh: () => setVersion((v) => v + 1),
        create,
        open,
        profile,
        notify,
        logout,
      }}
    >
      <div className="shell">
        <header className="topbar">
          <div className="top-inner">
            <a href="#home" aria-label="方育素材中心首页">
              <Brand />
            </a>
            <nav aria-label="主导航">
              {nav.map((n) => (
                <a key={n.id} href={'#' + n.id} aria-current={n.id === selected.id ? 'page' : undefined}>
                  <n.icon size={20} strokeWidth={n.id === selected.id ? 2.35 : 1.85} />
                  {n.label}
                </a>
              ))}
            </nav>
            <a href="#account" className="me" aria-label="个人账号">
              <Avatar person={user} />
              <span>{user.name}</span>
            </a>
          </div>
        </header>
        <main>
          {ssoError && (
            <div className="warning" role="alert">本次统一登录未完成。当前仍使用本站账号，请返回方育重新发起登录。</div>
          )}
          {pageView}
        </main>
      </div>
      {!fromSource && creating && <Upload kind={creating} close={() => create(undefined)} />}
      {manage && <ManageMember member={manage} close={() => setManage(undefined)} />}
      {stack.length > 0 && (
        <Details
          key={stack.length}
          id={stack.at(-1)!}
          close={() => setStack([])}
          back={stack.length > 1 ? () => setStack((s) => s.slice(0, -1)) : undefined}
        />
      )}
      {msg && (
        <div role="status" className="toast">
          <CheckCircle2 size={19} />
          {msg}
        </div>
      )}
    </AppContext.Provider>
  )
}
function App() {
  const [user, setUser] = useState<Person | null>()
  const [site, setSite] = useState(standalone)
  const [ssoError, setSsoError] = useState(() => new URLSearchParams(location.search).get('sso') === 'error')
  const [err, setErr] = useState('')
  const [tries, setTries] = useState(0)
  function logout() {
    history.replaceState(null, '', location.pathname)
    document.title = '方育素材中心'
    setSsoError(false)
    setUser(null)
  }
  function login(result: AuthResult) {
    if (ssoError) {
      history.replaceState(null, '', location.pathname + location.hash)
      setSite({ ...site, continue_url: null })
    }
    setSsoError(false)
    setUser(result.user)
  }
  useEffect(() => {
    setErr('')
    const controller = new AbortController()
    const request = <T,>(path: string) => api<T>(path, 'GET', undefined, controller.signal)
    Promise.all([
      request<SiteConfig>('/auth/config').catch((e) => {
        if (e instanceof HttpError && e.status === 404) return standalone
        throw e
      }),
      request<AuthResult>('/me').catch((e) => {
        if (e instanceof HttpError && e.status === 401) return null
        throw e
      }),
    ]).then(([config, me]) => {
      if (controller.signal.aborted) return
      setSite(siteConfig(config, new URL(location.href)))
      setUser(me?.user ?? null)
    }).catch((e) => {
      if (!controller.signal.aborted) setErr(errorText(e))
    })
    window.addEventListener('fy-expired', logout)
    return () => {
      controller.abort()
      window.removeEventListener('fy-expired', logout)
    }
  }, [tries])
  const continueTo = user && !ssoError && site.continue_url
  useEffect(() => {
    if (continueTo) location.replace(continueTo)
  }, [continueTo])
  if (user === undefined || continueTo)
    return (
      <div className="splash">
        <Brand />
        {err ? (
          <ErrorLine error={err} retry={() => setTries((i) => i + 1)} />
        ) : (
          <Spinner text={continueTo ? '正在返回方育' : '正在打开素材中心'} />
        )}
      </div>
    )
  if (!user) return <Auth site={site} ssoError={ssoError} onLogin={login} />
  return <Workspace user={user} site={site} ssoError={ssoError} logout={logout} />
}

createRoot(document.getElementById('root')!).render(<App />)
