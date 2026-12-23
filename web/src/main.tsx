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
import { AppContext, Avatar, Brand, Spinner, ErrorLine, useLoad } from './ui'
import Auth from './Auth'
import Upload from './Upload'
import Details from './Details'
import { Account, ManageMember } from './Account'
import { Home, Team, Library } from './Library'
import './style.css'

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

function Workspace({ user, logout }: { user: Person; logout: () => void }) {
  const [version, setVersion] = useState(0)
  const [path, setPath] = useState(location.hash.slice(1))
  const [member, selectMember] = useState<Person>()
  const [manage, setManage] = useState<Person>()
  const [creating, create] = useState<Kind>()
  const [stack, setStack] = useState<number[]>([])
  const [msg, setMsg] = useState('')
  const timer = useRef<number>(0)
  const admin = user.role === 'admin'
  const nav = [
    { id: 'home', label: admin ? '工作台' : '上传', icon: admin ? House : UploadCloud },
    { id: 'library', label: admin ? '素材库' : '我的提交', icon: FolderOpen },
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
    document.title = selected.label + ' · 方育素材中心'
  }, [selected.label])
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
    selected.id === 'library' ? (
      <Library key={path} initial={filter} />
    ) : selected.id === 'works' ? (
      <Library key="works" works />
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
        <main>{pageView}</main>
      </div>
      {creating && <Upload kind={creating} close={() => create(undefined)} />}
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
  const [err, setErr] = useState('')
  const [tries, setTries] = useState(0)
  function logout() {
    history.replaceState(null, '', location.pathname)
    document.title = '方育素材中心'
    setUser(null)
  }
  useEffect(() => {
    setErr('')
    api<AuthResult>('/me').then(
      (r) => setUser(r.user),
      (e) => {
        if (e instanceof HttpError && e.status === 401) logout()
        else setErr(errorText(e))
      },
    )
    window.addEventListener('fy-expired', logout)
    return () => window.removeEventListener('fy-expired', logout)
  }, [tries])
  if (user === undefined)
    return (
      <div className="splash">
        <Brand />
        {err ? (
          <ErrorLine error={err} retry={() => setTries((i) => i + 1)} />
        ) : (
          <Spinner text="正在打开素材中心" />
        )}
      </div>
    )
  if (!user) return <Auth onLogin={(r) => setUser(r.user)} />
  return <Workspace user={user} logout={logout} />
}

createRoot(document.getElementById('root')!).render(<App />)
