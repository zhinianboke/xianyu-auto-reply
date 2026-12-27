import { invoke, isTauri } from '@tauri-apps/api/core'
import { Database, Eye, EyeOff, KeyRound, Server, ShieldCheck } from 'lucide-react'
import { FormEvent, useEffect, useState } from 'react'
import './SetupWizard.css'

type DbType = 'sqlite' | 'mysql'
type SetupConfig = {
  dbType: DbType
  sqlitePath: string
  mysqlHost: string
  mysqlPort: number
  mysqlUser: string
  mysqlPassword: string
  mysqlDatabase: string
  redisHost: string
  redisPort: number
  redisUsername: string
  redisPassword: string
  redisDb: number
  redisEnabled: boolean
}
type SetupStatus = { configured: boolean; config: SetupConfig | null }

const DEFAULT_CONFIG: SetupConfig = {
  dbType: 'sqlite', sqlitePath: 'data/xianyu.db', mysqlHost: '', mysqlPort: 3306,
  mysqlUser: '', mysqlPassword: '', mysqlDatabase: '', redisHost: '', redisPort: 6379,
  redisUsername: '', redisPassword: '', redisDb: 0, redisEnabled: false,
}

function errorText(error: unknown): string {
  if (typeof error === 'string') return error
  if (error instanceof Error && error.message.trim()) return error.message
  return '连接测试失败，请检查填写内容后重试'
}

function SetupWizard({ onComplete }: { onComplete: () => void }) {
  const [config, setConfig] = useState<SetupConfig>(DEFAULT_CONFIG)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<'mysql' | 'redis' | 'next' | 'start' | null>(null)
  const [mysqlResult, setMysqlResult] = useState('')
  const [redisResult, setRedisResult] = useState('')
  const [error, setError] = useState('')
  const [complete, setComplete] = useState(false)
  const [showMysqlPassword, setShowMysqlPassword] = useState(false)
  const [showRedisPassword, setShowRedisPassword] = useState(false)

  useEffect(() => {
    let active = true
    invoke<SetupStatus>('get_setup_status')
      .then((status) => {
        if (active && status.configured && status.config) {
          setConfig(status.config)
          if (localStorage.getItem('desktop_setup_complete') === 'true') {
            setBusy('start')
            void (async () => {
              try {
                const running = await invoke<boolean>('local_services_running')
                if (!running) await invoke<string>('start_local_services')
                if (active) onComplete()
              } catch (reason) {
                if (active) setError(typeof reason === 'string' ? reason : '本机服务启动失败，请检查安装文件和服务配置后重试')
              } finally {
                if (active) setBusy(null)
              }
            })()
          }
        }
      })
      .catch((reason: unknown) => { if (active) setError(errorText(reason)) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [])

  const setField = <K extends keyof SetupConfig>(key: K, value: SetupConfig[K]) => {
    setConfig((current) => ({ ...current, [key]: value }))
    setError('')
    if (String(key).startsWith('mysql')) setMysqlResult('')
    if (String(key).startsWith('redis')) setRedisResult('')
  }

  const markConfigured = async () => {
    setBusy('start'); setError('')
    try {
      const running = await invoke<boolean>('local_services_running')
      if (!running) await invoke<string>('start_local_services')
      localStorage.setItem('desktop_setup_complete', 'true')
      onComplete()
    } catch (reason) {
      setError(typeof reason === 'string' ? reason : '本机服务启动失败，请检查安装文件和服务配置后重试')
    } finally { setBusy(null) }
  }

  const testMysql = async () => {
    setBusy('mysql'); setMysqlResult('正在测试 MySQL 连接…'); setError('')
    try { setMysqlResult(await invoke<string>('test_mysql', { config: { ...config, dbType: 'mysql' } })) }
    catch (reason) { setMysqlResult(errorText(reason)) }
    finally { setBusy(null) }
  }

  const testRedis = async () => {
    setBusy('redis'); setRedisResult('正在测试 Redis 连接…'); setError('')
    try { setRedisResult(await invoke<string>('test_redis', { config: { ...config, dbType: 'mysql' } })) }
    catch (reason) { setRedisResult(errorText(reason)) }
    finally { setBusy(null) }
  }

  const validate = (): string | null => {
    if (config.dbType === 'sqlite') return null
    if (!config.mysqlHost.trim() || !config.mysqlUser.trim() || !config.mysqlDatabase.trim()) return '请完整填写 MySQL 主机、用户名和数据库名'
    if (!Number.isInteger(config.mysqlPort) || config.mysqlPort < 1 || config.mysqlPort > 65535) return 'MySQL 端口必须是 1 到 65535 之间的整数'
    if (!config.redisHost.trim()) return '请填写 Redis 主机地址'
    if (!Number.isInteger(config.redisPort) || config.redisPort < 1 || config.redisPort > 65535) return 'Redis 端口必须是 1 到 65535 之间的整数'
    if (!Number.isInteger(config.redisDb) || config.redisDb < 0 || config.redisDb > 2147483647) return 'Redis 数据库编号必须是 0 到 2147483647 之间的整数'
    return null
  }

  const next = async (event: FormEvent) => {
    event.preventDefault()
    const validationError = validate()
    if (validationError) { setError(validationError); return }
    setBusy('next'); setError('')
    try {
      await invoke<string>('finish_setup', { config: { ...config, redisEnabled: config.dbType === 'mysql' } })
      setComplete(true)
    } catch (reason) {
      setError(errorText(reason))
    } finally { setBusy(null) }
  }

  const field = (
    label: string,
    key: keyof SetupConfig,
    type = 'text',
    options: { numeric?: boolean; reveal?: boolean; visible?: boolean } = {},
  ) => {
    if (options.visible === false) return null
    const value = String(config[key])
    const visibleType = options.reveal && ((key === 'mysqlPassword' && showMysqlPassword) || (key === 'redisPassword' && showRedisPassword))
      ? 'text' : type
    return <label className="setup-field" key={key}>
      <span>{label}</span>
      <span className="setup-input-wrap">
        <input
          disabled={busy !== null}
          type={visibleType}
          value={value}
          autoComplete={type === 'password' ? 'new-password' : 'off'}
          inputMode={options.numeric ? 'numeric' : undefined}
          onChange={(event) => setField(key, options.numeric ? Number(event.target.value || 0) as SetupConfig[typeof key] : event.target.value as SetupConfig[typeof key])}
        />
        {options.reveal && <button type="button" tabIndex={-1} className="setup-eye" aria-label={visibleType === 'password' ? `显示${label}` : `隐藏${label}`}
          onClick={() => key === 'mysqlPassword' ? setShowMysqlPassword((v) => !v) : setShowRedisPassword((v) => !v)}>
          {visibleType === 'password' ? <Eye size={17} /> : <EyeOff size={17} />}
        </button>}
      </span>
    </label>
  }

  if (!isTauri()) return <main className="setup-shell"><section className="setup-card"><h1>桌面安装向导</h1><p>请通过 Windows 桌面安装包启动此页面。</p></section></main>
  if (loading) return <main className="setup-shell"><section className="setup-card"><div className="setup-spinner" /><p>正在读取安装配置…</p></section></main>
  if (busy === 'start' && !complete) return <main className="setup-shell"><section className="setup-card"><div className="setup-spinner" /><p>正在启动本机服务…</p></section></main>
  if (complete) return <main className="setup-shell"><section className="setup-card setup-complete">
    <div className="setup-complete-icon"><ShieldCheck size={34} /></div>
    <p className="setup-kicker">安装向导 · 第 1 步完成</p>
    <h1>连接配置已保存</h1>
    <p>{config.dbType === 'sqlite' ? '已选择本地 SQLite，首次启动时将在应用数据目录创建数据库。' : 'MySQL 与 Redis 连接测试均已通过，配置已保存。'}</p>
    <div className="setup-summary"><Database size={18} /><span>{config.dbType === 'sqlite' ? '本地 SQLite' : `远程 MySQL · ${config.mysqlHost}:${config.mysqlPort}`}</span></div>
    <button className="setup-secondary-button" disabled={busy !== null} onClick={() => setComplete(false)}>返回修改连接配置</button>
    {error && <div className="setup-error" role="alert">{error}</div>}
    <button className="setup-next-button" disabled={busy !== null} onClick={markConfigured}>{busy === 'start' ? '正在启动本机服务…' : '进入系统'}</button>
  </section></main>

  return <main className="setup-shell">
    <section className="setup-card" aria-busy={busy !== null}>
      <div className="setup-heading">
        <div className="setup-brand-icon"><Database size={23} /></div>
        <div><p className="setup-kicker">闲鱼自动回复系统 · 首次设置</p><h1>配置数据库连接</h1><p className="setup-subtitle">选择数据存储方式，完成后即可进入下一步。</p></div>
      </div>

      <form onSubmit={next}>
        <fieldset className="setup-db-options" disabled={busy !== null}>
          <legend>数据库类型</legend>
          <label className={`setup-option ${config.dbType === 'sqlite' ? 'selected' : ''}`}>
            <input type="radio" name="dbType" value="sqlite" checked={config.dbType === 'sqlite'} onChange={() => { setField('dbType', 'sqlite'); setMysqlResult(''); setRedisResult('') }} />
            <span className="setup-option-icon"><Database size={20} /></span>
            <span><strong>本地 SQLite</strong><small>数据保存在本机，无需配置数据库或 Redis。</small></span>
          </label>
          <label className={`setup-option ${config.dbType === 'mysql' ? 'selected' : ''}`}>
            <input type="radio" name="dbType" value="mysql" checked={config.dbType === 'mysql'} onChange={() => setField('dbType', 'mysql')} />
            <span className="setup-option-icon"><Server size={20} /></span>
            <span><strong>远程 MySQL</strong><small>连接远程 MySQL 和 Redis 服务。</small></span>
          </label>
        </fieldset>

        {config.dbType === 'mysql' && <div className="setup-connections">
          <section className="setup-connection-card">
            <div className="setup-section-heading"><div><h2>MySQL 连接信息</h2><p>填写主机、端口、账号和数据库名。</p></div>
              <button type="button" className="setup-test-button" disabled={busy !== null} onClick={testMysql}>{busy === 'mysql' ? '测试中…' : '测试连接'}</button></div>
      <div className="setup-fields-grid">
              {field('主机地址', 'mysqlHost')}{field('端口', 'mysqlPort', 'text', { numeric: true })}
              {field('用户名', 'mysqlUser')}{field('密码', 'mysqlPassword', 'password', { reveal: true })}
              {field('数据库名', 'mysqlDatabase')}
            </div>
            {mysqlResult && <p className={`setup-test-result ${mysqlResult.includes('成功') ? 'success' : mysqlResult.startsWith('正在') ? 'pending' : 'failure'}`} role="status">{mysqlResult}</p>}
          </section>
          <section className="setup-connection-card">
            <div className="setup-section-heading"><div><h2>Redis 连接信息</h2><p>填写 Redis 主机和认证信息。</p></div>
              <button type="button" className="setup-test-button" disabled={busy !== null} onClick={testRedis}>{busy === 'redis' ? '测试中…' : '测试连接'}</button></div>
            <div className="setup-fields-grid">
              {field('主机地址', 'redisHost')}{field('端口', 'redisPort', 'text', { numeric: true })}
              {field('用户名（可选）', 'redisUsername')}{field('密码（可选）', 'redisPassword', 'password', { reveal: true })}
              {field('数据库编号', 'redisDb', 'text', { numeric: true })}
            </div>
            {redisResult && <p className={`setup-test-result ${redisResult.includes('成功') ? 'success' : redisResult.startsWith('正在') ? 'pending' : 'failure'}`} role="status">{redisResult}</p>}
          </section>
        </div>}

        {config.dbType === 'sqlite' && <div className="setup-fields-grid setup-sqlite-path">
          {field('数据库文件名', 'sqlitePath')}
        </div>}
        {config.dbType === 'sqlite' && <div className="setup-sqlite-note"><KeyRound size={19} /><span><strong>无需远程连接配置</strong><small>下一步会检查本地数据库目录写入能力，然后保存 SQLite 设置。Redis 默认关闭。</small></span></div>}
        {error && <div className="setup-error" role="alert">{error}</div>}
        <div className="setup-footer"><span>{config.dbType === 'sqlite' ? '数据将保存在本机应用目录' : '下一步会再次自动测试 MySQL 和 Redis'}</span>
          <button type="submit" className="setup-next-button" disabled={busy !== null}>{busy === 'next' ? '正在检查并保存…' : '下一步'}</button></div>
      </form>
    </section>
    <p className="setup-footnote">连接密码只用于连接测试及保存设置，不会显示在页面状态消息中。</p>
  </main>
}

export default SetupWizard

