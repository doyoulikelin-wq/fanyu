import { useEffect, useState, type FormEvent } from 'react'
import {
  ArrowDownToLine,
  ChevronRight,
  FileKey2,
  KeyRound,
  LogOut,
  Plug,
  Plus,
  RefreshCw,
  Smartphone,
  UserRoundPlus,
} from 'lucide-react'
import { api, API, errorText, when, type Person } from './api'
import { Avatar, Copy, ErrorLine, Reveal, Sheet, Spinner, useApp, useLoad } from './ui'
import { Password } from './Auth'

type Action = 'password' | 'recovery-code' | 'invite' | 'token' | 'exit'
type Settings = {
  invite: string
  tokens: { id: number; name: string; created_at: string; last_used: string | null }[]
}

export function ManageMember({ member, close }: { member: Person; close: () => void }) {
  const { refresh, notify } = useApp()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [code, setCode] = useState('')
  const [confirm, setConfirm] = useState<'reset' | 'change'>()
  async function run() {
    setError('')
    setBusy(true)
    try {
      const path = '/users/' + member.id
      if (confirm === 'reset') {
        const r = await api<{ code: string }>(path + '/reset', 'POST', {})
        setCode(r.code)
      } else {
        await api(path, 'PATCH', { active: !member.active })
        notify(member.active ? '员工账号已停用' : '已重新启用账号')
        refresh()
        close()
      }
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Sheet title="成员管理" close={close} busy={busy}>
      <div className="sheet-body stack">
        <div className="row">
          <Avatar person={member} />
          <div className="min0">
            <b>{member.name}</b>
            <p>
              {member.username} · {member.department || '未填写门店'}
            </p>
          </div>
        </div>
        {code ? (
          <>
            <Reveal
              secret={code}
              label="临时恢复码"
              desc="仅在此显示一次，30 分钟内有效。核实本人身份后私下告知，对方在登录页点「忘记密码」即可重置。"
            />
            <button className="primary" onClick={close}>
              完成
            </button>
          </>
        ) : confirm ? (
          <>
            <div className="sample">
              {confirm === 'reset'
                ? '请先核实员工身份。生成新码会使该账号上一次的临时码失效。'
                : member.active
                  ? '停用后该成员将退出登录，相关文件与作品暂停访问，原始资料将保留。'
                  : '重新启用后，该成员可再次登录，相关素材可按原授权使用。'}
            </div>
            <ErrorLine error={error} />
            <button className="primary" onClick={run} disabled={busy}>
              {confirm === 'reset' ? '确认生成临时码' : member.active ? '确认停用' : '确认启用'}
            </button>
            <button className="link" onClick={() => setConfirm(undefined)}>
              返回
            </button>
          </>
        ) : (
          <>
            {member.active && (
              <button className="secondary" onClick={() => setConfirm('reset')}>
                <KeyRound size={18} />
                生成临时恢复码
              </button>
            )}
            <button
              className={'secondary' + (member.active ? ' danger' : '')}
              onClick={() => setConfirm('change')}
            >
              {member.active ? '停用账号' : '重新启用账号'}
            </button>
          </>
        )}
      </div>
    </Sheet>
  )
}

function AccountAction({
  action,
  close,
  update,
  invite,
}: {
  action: Action
  close: () => void
  update: () => void
  invite?: string
}) {
  const { logout } = useApp()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [secret, setSecret] = useState('')
  const [rotate, setRotate] = useState(false)
  const titles = {
    password: '修改密码',
    'recovery-code': '更换恢复码',
    token: '创建 Codex 令牌',
    invite: '邀请员工',
    exit: '退出登录',
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    setError('')
    const form = Object.fromEntries(new FormData(e.currentTarget))
    if (action === 'password' && form.password !== form.confirm) {
      setError('两次输入的密码不一致')
      return
    }
    setBusy(true)
    try {
      if (action === 'exit') {
        await api('/auth/logout', 'POST', {})
        logout()
        return
      }
      if (action === 'invite') {
        await api('/manage/invite', 'POST', {})
        setRotate(false)
      } else if (action === 'token')
        setSecret((await api<{ token: string }>('/manage/tokens', 'POST', form)).token)
      else setSecret((await api<{ recovery_code: string }>('/auth/' + action, 'POST', form)).recovery_code)
      update()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  const employeeUrl = location.origin + '/fy/'
  return (
    <Sheet close={close} title={titles[action]} busy={busy}>
      <form className="sheet-body stack" onSubmit={submit}>
        {secret ? (
          <>
            <Reveal
              secret={secret}
              label={action === 'token' ? '访问令牌' : '新的个人恢复码'}
              desc={
                action === 'token'
                  ? '仅此一次显示。仅在自己的电脑里配置，不要把令牌粘贴到聊天或发给其他人。'
                  : '已更新。旧恢复码已失效，请妥善保存新码。'
              }
            />
            <button className="primary" type="button" onClick={close}>
              已保存
            </button>
          </>
        ) : action === 'invite' ? (
          invite ? (
            <>
              {rotate ? (
                <>
                  <p>更新后，原邀请码立即失效，已注册的员工不受影响。</p>
                  <button className="primary" disabled={busy}>
                    确定更新
                  </button>
                  <button type="button" className="link" onClick={() => setRotate(false)}>
                    取消
                  </button>
                </>
              ) : (
                <>
                  <Reveal
                    secret={invite}
                    label="团队邀请码"
                    desc="仅发给内部员工。员工打开下方网址，选择「注册员工账号」，填写邀请码即可。"
                  />
                  <div className="between wrap">
                    <code>{employeeUrl}</code>
                    <Copy value={employeeUrl} text="复制网址" />
                  </div>
                  <button type="button" className="secondary" onClick={() => setRotate(true)}>
                    <RefreshCw size={17} />
                    更新邀请码
                  </button>
                </>
              )}
            </>
          ) : (
            <Spinner />
          )
        ) : (
          <>
            {action === 'token' ? (
              <>
                <p className="muted">
                  可查阅和下载团队资料、上传成片、修改关联与播放量。不能管理账号或改变已有授权。
                </p>
                <label className="field">
                  令牌名称
                  <input name="name" required maxLength={50} placeholder="如 办公室电脑" />
                </label>
              </>
            ) : action === 'exit' ? (
              <p>确定要退出本设备吗？下次打开时需要重新登录。</p>
            ) : action === 'password' ? (
              <>
                <Password name="current_password" label="当前密码" auto="current-password" />
                <Password label="新密码" />
                <Password name="confirm" label="确认新密码" />
                <p className="hint">修改后其他设备将退出，已创建的 Codex 令牌和旧恢复码也将失效。</p>
              </>
            ) : (
              <>
                <p className="muted">恢复码可用于忘记密码时重新登录。更换后旧恢复码和临时码将失效。</p>
                <Password auto="current-password" label="当前密码" />
              </>
            )}
            <button className="primary" type="submit" disabled={busy}>
              {busy
                ? '请稍候…'
                : action === 'token'
                  ? '创建令牌'
                  : action === 'exit'
                    ? '确认退出'
                    : action === 'recovery-code'
                      ? '生成新恢复码'
                      : '确认修改'}
            </button>
          </>
        )}
        <ErrorLine error={error} />
      </form>
    </Sheet>
  )
}
function AdminSettings({ showInvite }: { showInvite: boolean }) {
  const { data, error, retry } = useLoad<Settings>('/manage')
  const [action, setAction] = useState<Action>()
  const [revoking, setRevoking] = useState<number>()
  const [err, setErr] = useState('')
  const { notify } = useApp()
  useEffect(() => {
    if (showInvite) setAction('invite')
  }, [showInvite])
  async function revoke(id: number) {
    try {
      await api('/manage/tokens/' + id, 'DELETE')
      setRevoking(undefined)
      notify('已撤销令牌')
      retry()
    } catch (e) {
      setErr(errorText(e))
    }
  }
  return (
    <>
      <section className="panel">
        <button className="preference" onClick={() => setAction('invite')}>
          <UserRoundPlus size={21} />
          <span>邀请员工</span>
          <ChevronRight size={18} />
        </button>
        <ErrorLine error={error} retry={retry} />
      </section>
      <section className="panel stack connector">
        <h2 className="inline">
          <Plug size={21} />
          Codex 接入
        </h2>
        <p className="muted">
          将团队的素材、灵感和成片接入你电脑上的 Codex。每台电脑使用单独令牌，随时可撤销。
        </p>
        <div className="row wrap">
          <a className="secondary" href={API + '/manage/connector'} download>
            <ArrowDownToLine size={17} />
            下载接入包
          </a>
          <button className="secondary" onClick={() => setAction('token')}>
            <Plus size={18} />
            创建令牌
          </button>
        </div>
        <details>
          <summary>如何连接管理员的 Codex？</summary>
          <ol>
            <li>电脑下载并解压接入包，按 README 安装依赖。</li>
            <li>在网页创建令牌，运行配置命令，粘贴本站网址，核对后私下输入令牌。</li>
            <li>按终端提示添加 MCP 配置，重启客户端后让 Codex 搜索方育素材。</li>
          </ol>
        </details>
        {data?.tokens.map((t) => (
          <div className="between token" key={t.id}>
            <div className="min0">
              <b>{t.name}</b>
              <small>
                {t.last_used
                  ? '最近使用 ' + when(t.last_used, true)
                  : '尚未使用 · 创建于 ' + when(t.created_at, true)}
              </small>
            </div>
            {revoking === t.id ? (
              <div className="row">
                <button className="danger" onClick={() => revoke(t.id)}>
                  确认撤销
                </button>
                <button onClick={() => setRevoking(undefined)}>取消</button>
              </div>
            ) : (
              <button type="button" className="danger" onClick={() => setRevoking(t.id)}>
                撤销
              </button>
            )}
          </div>
        ))}
        <ErrorLine error={err} />
      </section>
      {action && (
        <AccountAction
          action={action}
          invite={data?.invite}
          close={() => {
            setAction(undefined)
            if (showInvite) history.replaceState(null, '', '#account')
          }}
          update={retry}
        />
      )}
    </>
  )
}
export function Account({ showInvite }: { showInvite: boolean }) {
  const { user } = useApp()
  const [action, setAction] = useState<Action>()
  const admin = user.role === 'admin'
  const [version, increment] = useState(0)
  return (
    <div className="page account">
      <div className="titlebar">
        <h1>我的</h1>
      </div>
      <section className="panel user-panel">
        <Avatar person={user} />
        <div className="min0">
          <h2>
            {user.name} <span className="tag">{admin ? '管理员' : '员工'}</span>
          </h2>
          <p>
            {user.username}
            {user.department ? ' · ' + user.department : ''}
          </p>
        </div>
      </section>
      {admin && <AdminSettings key={version} showInvite={showInvite} />}
      <section className="panel">
        <button className="preference" onClick={() => setAction('password')}>
          <KeyRound size={20} />
          <span>修改密码</span>
          <ChevronRight size={18} />
        </button>
        <button className="preference" onClick={() => setAction('recovery-code')}>
          <FileKey2 size={20} />
          <span>更换恢复码</span>
          <ChevronRight size={18} />
        </button>
        <div className="preference">
          <Smartphone size={20} />
          <span>保持登录</span>
          <small>已开启</small>
        </div>
        <p className="hint">在本设备持续使用会自动续期。公用设备使用完毕请主动退出。</p>
      </section>
      <section className="panel">
        <details>
          <summary>素材使用与隐私</summary>
          <p>
            方育在本服务器保存上传内容、生成预览、识别画面与语音以便内部搜索。团队负责人可查看、下载和通过已授权的
            Codex 访问。请按素材实际权属选择使用范围，合成需本人确认。
          </p>
          <p>
            可在每份素材详情变更授权。资料保留供团队按授权使用，申请删除或处理已经导出的副本请联系团队负责人。
          </p>
        </details>
      </section>
      <button className="secondary logout" onClick={() => setAction('exit')}>
        <LogOut size={18} />
        退出登录
      </button>
      {action && (
        <AccountAction
          action={action}
          close={() => setAction(undefined)}
          update={() => increment((v) => v + 1)}
        />
      )}
    </div>
  )
}
