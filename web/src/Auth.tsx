import { useState, type FormEvent } from 'react'
import { ArrowLeft, Eye, EyeOff, LoaderCircle, ShieldCheck, CheckCircle2, LogIn } from 'lucide-react'
import { api, errorText, type AuthResult } from './api'
import { Brand, ErrorLine, Reveal } from './ui'
import type { SiteConfig } from './site'

export function Password({
  name = 'password',
  label = '密码',
  auto = 'new-password',
  placeholder = auto === 'current-password' ? '请输入当前密码' : '至少 8 位字符',
}: {
  name?: string
  label?: string
  auto?: string
  placeholder?: string
}) {
  const [show, set] = useState(false)
  return (
    <label className="field">
      {label}
      <span className="password">
        <input
          placeholder={placeholder}
          name={name}
          type={show ? 'text' : 'password'}
          minLength={auto === 'current-password' ? 6 : 8}
          maxLength={128}
          autoComplete={auto}
          required
        />
        <button type="button" aria-label={show ? '隐藏密码' : '显示密码'} onClick={() => set(!show)}>
          {show ? <EyeOff size={19} /> : <Eye size={19} />}
        </button>
      </span>
    </label>
  )
}
type Mode = 'login' | 'register' | 'recover'
export default function Auth({ onLogin, site, ssoError }: {
  onLogin: (result: AuthResult) => void
  site: SiteConfig
  ssoError: boolean
}) {
  const [mode, setMode] = useState<Mode>('login')
  const [localLogin, setLocalLogin] = useState(false)
  const management = site.site === 'management'
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [result, setResult] = useState<AuthResult>()
  const [account, setAccount] = useState('')
  const login = mode === 'login',
    reg = mode === 'register'
  const loginTitle = management ? '方育本地登录' : site.continue_url ? '登录小捷' : '登录'
  const jump = (target: Mode) => {
    setMode(target)
    setErr('')
    window.scrollTo(0, 0)
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = Object.fromEntries(new FormData(e.currentTarget))
    if (account.trim().toLowerCase().startsWith('cn:')) {
      setErr('小捷同步账号请使用小捷统一登录。')
      return
    }
    if (!login && form.password !== form.confirm) {
      setErr('两次输入的密码不一致')
      return
    }
    setErr('')
    setBusy(true)
    try {
      const data = await api<AuthResult>('/auth/' + mode, 'POST', form)
      if (data.recovery_code) setResult(data)
      else onLogin(data)
    } catch (e) {
      setErr(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <main className={'auth ' + (login && !result ? 'login' : 'join')}>
      <div className="auth-card">
        <aside className="auth-art">
          <Brand />
          <img className="illustration" src="/fy/studio.svg" alt="" />
          <div className="slogan">
            <b>每一份灵感，都有出处。</b>
            <span>收集门店素材，记录创意，分享作品。</span>
          </div>
        </aside>
        <section className="auth-content">
          {result ? (
            <div className="stack">
              <CheckCircle2 size={42} className="success" />
              <h1>{reg ? '注册成功' : '密码已重置'}</h1>
              <p className="muted">欢迎，{result.user.name}。请先保管好恢复码。</p>
              <Reveal
                secret={result.recovery_code!}
                desc="仅在此显示一次。忘记密码时可用它找回账号，请单独保存，不要发给别人。"
              />
              <button className="primary" onClick={() => onLogin(result)}>
                {site.continue_url ? '我已保存，返回方育' : '我已保存，进入素材中心'}
              </button>
            </div>
          ) : site.login_url && !localLogin ? (
            <div className="auth-form">
              <h1>登录方育</h1>
              <p className="muted">使用小捷账号查看同步的素材和投稿记录。</p>
              {ssoError && <ErrorLine error="小捷登录未完成，请重试。若账号已停用，请联系管理员。" />}
              <a className="primary" href={site.login_url}>
                <LogIn size={19} />
                使用小捷账号登录
              </a>
              <button type="button" className="secondary" onClick={() => setLocalLogin(true)}>
                方育本地账号登录
              </button>
            </div>
          ) : (
            <form className="auth-form" onSubmit={submit} key={mode}>
              {(!login || site.login_url) && (
                <button
                  type="button"
                  className="inline back"
                  onClick={() => {
                    if (login) setLocalLogin(false)
                    jump('login')
                  }}
                >
                  <ArrowLeft size={18} />
                  {login ? '返回小捷统一登录' : '返回登录'}
                </button>
              )}
              <h1>{login ? loginTitle : reg ? '注册员工账号' : '找回密码'}</h1>
              <p className="muted">
                {login
                  ? management
                    ? site.login_url
                      ? '仅限原方育账号。小捷账号请使用统一登录。'
                      : '仅限原方育账号。小捷统一登录暂不可用，请使用管理站域名访问或稍后刷新。'
                    : site.continue_url
                      ? '使用小捷账号登录后，将自动返回方育。'
                      : '登录后即可上传素材、分享创意。'
                  : reg
                    ? '使用团队负责人发给你的邀请码注册。'
                    : '使用个人恢复码，或向负责人申请 30 分钟有效的临时码。'}
              </p>
              {ssoError && login && !site.login_url && (
                <ErrorLine error="统一登录未完成，请返回方育重新发起登录。" />
              )}
              <label className="field">
                账号
                <input
                  name="username"
                  value={account}
                  onChange={(e) => setAccount(e.target.value)}
                  minLength={3}
                  maxLength={32}
                  autoComplete="username"
                  autoCapitalize="none"
                  spellCheck={false}
                  required
                  placeholder={reg ? '3–32 位字母、数字或 . - _' : '请输入账号'}
                />
              </label>
              {reg && (
                <>
                  <div className="pair">
                    <label className="field">
                      姓名
                      <input name="name" autoComplete="name" maxLength={40} required placeholder="真实姓名" />
                    </label>
                    <label className="field">
                      门店 / 部门
                      <input
                        name="department"
                        autoComplete="organization"
                        maxLength={60}
                        placeholder="选填"
                      />
                    </label>
                  </div>
                  <label className="field">
                    团队邀请码
                    <input name="invite" autoComplete="off" required placeholder="请输入邀请码" />
                  </label>
                </>
              )}
              {mode === 'recover' && (
                <label className="field">
                  恢复码或临时码
                  <input name="code" autoComplete="off" placeholder="请输入恢复码或临时码" required />
                </label>
              )}
              <Password
                label={login ? '密码' : reg ? '设置密码' : '新密码'}
                auto={login ? 'current-password' : 'new-password'}
                placeholder={login ? '请输入密码' : undefined}
              />
              {!login && <Password name="confirm" label="确认密码" placeholder="再次输入密码" />}
              {login && (
                <div className="between login-tools">
                  <span className="inline">
                    <ShieldCheck size={16} />
                    自动保持登录
                  </span>
                  <button type="button" className="link" onClick={() => jump('recover')}>
                    忘记密码？
                  </button>
                </div>
              )}
              <ErrorLine error={err} />
              <button className="primary" type="submit" disabled={busy}>
                {busy ? (
                  <LoaderCircle size={21} className="spin" />
                ) : login ? (
                  '登录'
                ) : reg ? (
                  '注册并登录'
                ) : (
                  '重置密码并登录'
                )}
              </button>
              {login && !management && (
                <div className="new-account">
                  还没有账号？
                  <button type="button" className="link" onClick={() => jump('register')}>
                    注册员工账号
                  </button>
                </div>
              )}
            </form>
          )}
        </section>
      </div>
    </main>
  )
}
