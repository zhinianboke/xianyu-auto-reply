/** 公开自助解封：付款确认、匿名订单恢复及结果查询。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { AlertCircle, CheckCircle, Loader2, Unlock } from 'lucide-react'
import { QRCodeSVG } from 'qrcode.react'
import { Link } from 'react-router-dom'
import { checkUnblockIdentity, createUnblockOrder, getUnblockOptions, getUnblockStatus } from '@/api/selfUnblock'
import type { UnblockIdentity, UnblockOptions, UnblockPayment } from '@/api/selfUnblock'
import { AuthNavbar, PublicPageFooter } from '@/components/common/AuthNavbar'
import { ConfirmModal } from '@/components/common/ConfirmModal'
import { useUIStore } from '@/store/uiStore'
import type { ZzcodePayType } from '@/types'
import { getApiErrorMessage } from '@/utils/apiError'

const RECEIPT_KEY = 'self-unblock-receipt'
const POLL_INTERVAL = 3000
const PAY_PROTOCOLS = new Set(['https:', 'http:', 'alipay:', 'alipays:', 'weixin:', 'mqqapi:', 'mqq:'])

interface UnblockReceipt { orderNo: string; token: string }

/** 只在本标签页保存查询凭证，刷新页面后可继续查订单。 */
function readReceipt(): UnblockReceipt | null {
  const saved = sessionStorage.getItem(RECEIPT_KEY)
  if (!saved) return null
  const [orderNo, token, extra] = saved.split(':')
  return extra === undefined && /^[a-zA-Z0-9]{1,64}$/.test(orderNo) && /^[\w-]{43}$/.test(token) ? { orderNo, token } : null
}

/** 仅允许网页支付和已知支付应用协议。 */
function paymentLink(value?: string | null): string | null {
  if (!value) return null
  try {
    const url = new URL(value)
    return PAY_PROTOCOLS.has(url.protocol) ? url.href : null
  } catch {
    return null
  }
}

export function SelfUnblock() {
  const addToast = useUIStore((state) => state.addToast)
  const [username, setUsername] = useState('')
  const [email, setEmail] = useState('')
  const [identity, setIdentity] = useState<UnblockIdentity | null>(null)
  const [options, setOptions] = useState<UnblockOptions | null>(null)
  const [payType, setPayType] = useState<ZzcodePayType | ''>('')
  const [loading, setLoading] = useState(true)
  const [optionsError, setOptionsError] = useState('')
  const [receipt, setReceipt] = useState<UnblockReceipt | null>(null)
  const [payment, setPayment] = useState<UnblockPayment | null>(null)
  const [pollError, setPollError] = useState('')
  const [querying, setQuerying] = useState(false)
  const [pollRetry, setPollRetry] = useState(0)
  const optionsRequest = useRef<AbortController | null>(null)
  const mounted = useRef(false)
  const busy = useRef(false)

  const loadOptions = useCallback(async () => {
    optionsRequest.current?.abort()
    const request = new AbortController()
    optionsRequest.current = request
    setLoading(true)
    setOptions(null)
    setOptionsError('')
    try {
      const result = await getUnblockOptions(request.signal)
      if (request.signal.aborted) return
      if (!result.success || !result.data) {
        setOptionsError(result.message || '读取解封配置失败')
        return
      }
      setOptions(result.data)
      const payTypes = result.data.pay_types
      setPayType(payTypes.length === 1 ? payTypes[0].value : '')
    } catch (reason) {
      if (!request.signal.aborted) setOptionsError(getApiErrorMessage(reason, '读取解封配置失败'))
    } finally {
      if (!request.signal.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    mounted.current = true
    let saved: UnblockReceipt | null = null
    try {
      saved = readReceipt()
    } catch {
      addToast({ type: 'warning', message: '无法读取本标签页保存的支付订单' })
    }
    if (saved) {
      setReceipt(saved)
      setLoading(false)
    } else {
      void loadOptions()
    }
    return () => {
      mounted.current = false
      optionsRequest.current?.abort()
    }
  }, [addToast, loadOptions])

  useEffect(() => {
    if (!receipt) return
    const request = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const poll = async (showProgress: boolean) => {
      if (showProgress) setQuerying(true)
      try {
        const result = await getUnblockStatus(receipt.orderNo, receipt.token, request.signal)
        if (request.signal.aborted) return
        if (!result.success || !result.data) {
          setPollError(result.message || '查询支付结果失败')
          return
        }
        setPayment(result.data)
        if (result.data.status === 'pending') timer = setTimeout(() => void poll(false), POLL_INTERVAL)
      } catch (reason) {
        if (!request.signal.aborted) setPollError(getApiErrorMessage(reason, '查询支付结果失败'))
      } finally {
        if (showProgress && !request.signal.aborted) setQuerying(false)
      }
    }
    void poll(true)
    return () => { request.abort(); clearTimeout(timer) }
  }, [receipt, pollRetry])

  const prepare = async (event: FormEvent) => {
    event.preventDefault()
    if (loading || busy.current || !options || (options.pay_types.length > 1 && !payType)) return
    if (!username.trim() && !email.trim()) {
      addToast({ type: 'error', message: '请填写用户名或邮箱' })
      return
    }
    busy.current = true
    setLoading(true)
    try {
      const result = await checkUnblockIdentity({ username: username.trim(), email: email.trim() })
      if (!mounted.current) return
      if (!result.success || !result.data) {
        addToast({ type: 'error', message: result.message || '输入信息校验失败' })
        return
      }
      setIdentity(result.data)
    } catch (reason) {
      if (mounted.current) addToast({ type: 'error', message: getApiErrorMessage(reason, '输入信息校验失败') })
    } finally {
      busy.current = false
      if (mounted.current) setLoading(false)
    }
  }

  const confirm = async () => {
    if (!identity || loading || busy.current) return
    busy.current = true
    setLoading(true)
    try {
      const result = await createUnblockOrder(identity, payType || undefined)
      const order = result.data
      if (order?.order_no && order.query_token) {
        const current = { orderNo: order.order_no, token: order.query_token }
        try {
          sessionStorage.setItem(RECEIPT_KEY, [current.orderNo, current.token].join(':'))
        } catch {
          if (mounted.current) addToast({ type: 'warning', message: '订单暂无法保存在本标签页，请勿关闭或刷新页面' })
        }
        if (mounted.current) {
          setPayment(order)
          setReceipt(current)
          setIdentity(null)
        }
      }
      if (mounted.current && (!result.success || !order?.query_token)) {
        const message = result.message || '生成解封订单失败'
        if (order?.order_no) setPollError(message)
        else addToast({ type: 'error', message })
      }
    } catch (reason) {
      if (mounted.current) addToast({ type: 'error', message: getApiErrorMessage(reason, '生成解封订单失败') })
    } finally {
      busy.current = false
      if (mounted.current) setLoading(false)
    }
  }

  /** 先清除订单恢复凭证，再返回填写界面，避免刷新后重新显示旧二维码。 */
  const startOver = () => {
    if (loading || querying || busy.current) return
    try {
      sessionStorage.removeItem(RECEIPT_KEY)
    } catch {
      addToast({ type: 'error', message: '无法清除本标签页保存的订单，请稍后重试' })
      return
    }
    setReceipt(null)
    setPayment(null)
    setIdentity(null)
    setPollError('')
    setQuerying(false)
    void loadOptions()
  }

  const paidOrder = payment?.status === 'paid' ? payment : null
  const noLongerPayable = payment?.status === 'expired' || payment?.status === 'failed'
  const payUrl = paymentLink(payment?.pay_url)

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-900 dark:text-slate-100">
      <AuthNavbar />
      <main className="mx-auto max-w-xl px-4 pb-10 pt-20">
        <nav aria-label="面包屑" className="mb-3 flex gap-2 text-sm text-slate-500 dark:text-slate-400">
          <Link className="hover:text-[rgb(var(--color-primary))]" to="/">首页</Link>
          <span aria-hidden="true">/</span><span aria-current="page">自助解封</span>
        </nav>
        <section className="vben-card relative" aria-busy={loading || querying}>
          <div className="vben-card-header">
            <h1 className="vben-card-title"><Unlock className="h-5 w-5" />自助解封</h1>
          </div>
          <div className="vben-card-body">
            {(loading || querying) && !identity && (
              <div role="status" className="absolute inset-0 z-10 flex items-center justify-center gap-2 rounded-lg bg-white/85 dark:bg-slate-900/85">
                <Loader2 className="h-5 w-5 animate-spin text-[rgb(var(--color-primary))]" />
                {querying ? '查询支付结果中' : '处理中'}
              </div>
            )}
            {receipt ? (
              <div className="min-h-28 space-y-4 text-center">
                {paidOrder ? (
                  <>
                    {paidOrder.account_enabled
                      ? <CheckCircle className="mx-auto h-12 w-12 text-emerald-500" />
                      : <AlertCircle className="mx-auto h-12 w-12 text-amber-500" />}
                    <p role="status">{paidOrder.result_message}</p>
                    {paidOrder.account_enabled && <Link className="btn-ios-primary" to="/login">前往登录</Link>}
                  </>
                ) : (
                  <>
                    {payment && <p>支付金额：<strong>¥{payment.amount}</strong></p>}
                    {payment?.qr_code && !noLongerPayable && (
                      <div className="mx-auto w-fit max-w-full rounded-lg bg-white p-3">
                        <QRCodeSVG className="h-auto max-w-full" value={payment.qr_code} size={200} title="解封支付二维码" />
                      </div>
                    )}
                    {payUrl && !noLongerPayable && (
                      <a href={payUrl} target="_blank" rel="noopener noreferrer" className="btn-ios-primary">打开支付页面</a>
                    )}
                    {payment?.pay_url && !payUrl && !noLongerPayable && !payment.qr_code && (
                      <p role="alert" className="text-sm text-red-600 dark:text-red-400">支付链接格式异常，请联系管理员核查。</p>
                    )}
                    {payment && (
                      <p role="status" className="text-sm text-slate-500 dark:text-slate-400">
                        {payment.result_message || (noLongerPayable ? '订单已失效；已付款请联系管理员核查，勿重复付款。' : '等待支付结果')}
                      </p>
                    )}
                  </>
                )}
                <p className="break-all text-xs text-slate-500 dark:text-slate-400">订单号：{receipt.orderNo}</p>
                {pollError && !paidOrder && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{pollError}</p>}
                <div className="flex flex-wrap justify-center gap-2">
                  {!paidOrder && (
                    <button type="button" className="btn-ios-secondary" disabled={querying}
                      onClick={() => { setPollError(''); setPollRetry((value) => value + 1) }}>重新查询支付结果</button>
                  )}
                  <button type="button" className="btn-ios-secondary" disabled={loading || querying} onClick={startOver}>重新输入</button>
                </div>
              </div>
            ) : optionsError ? (
              <div role="alert" className="space-y-3">
                <p>{optionsError}</p>
                <button type="button" className="btn-ios-secondary" disabled={loading} onClick={() => void loadOptions()}>重新加载</button>
              </div>
            ) : (
              <form noValidate className="space-y-4" onSubmit={(event) => void prepare(event)}>
                <p className="text-sm text-slate-500 dark:text-slate-400">用户名和邮箱任选一项；同时填写时须属于同一用户。</p>
                <label className="input-group block">
                  <span className="input-label">用户名</span>
                  <input className="input-ios" value={username} maxLength={64} autoComplete="username"
                    disabled={loading} onChange={(event) => setUsername(event.target.value)} placeholder="请输入用户名" />
                </label>
                <label className="input-group block">
                  <span className="input-label">邮箱</span>
                  <input className="input-ios" type="email" value={email} maxLength={255} autoComplete="email"
                    disabled={loading} onChange={(event) => setEmail(event.target.value)} placeholder="请输入邮箱" />
                </label>
                {options && <p>解封金额：<strong>¥{options.amount}</strong></p>}
                {options && options.pay_types.length > 1 && (
                  <fieldset className="space-y-2">
                    <legend className="input-label">支付方式</legend>
                    <div className="flex flex-wrap gap-2">
                      {options.pay_types.map((option) => (
                        <button type="button" key={option.value} aria-pressed={payType === option.value} disabled={loading}
                          onClick={() => setPayType(option.value)} className={payType === option.value ? 'btn-ios-primary' : 'btn-ios-secondary'}>
                          {option.label}
                        </button>
                      ))}
                    </div>
                  </fieldset>
                )}
                <button type="submit" className="btn-ios-primary w-full"
                  disabled={loading || !options || (options.pay_types.length > 1 && !payType)}>解封</button>
              </form>
            )}
          </div>
        </section>
        <PublicPageFooter />
      </main>
      <ConfirmModal isOpen={!!identity} title="确认解封信息" cancelText="重新输入" loading={loading}
        onConfirm={() => void confirm()} onCancel={() => { if (!busy.current) setIdentity(null) }}
        message={identity && (
          <div className="space-y-2 break-words text-left">
            {identity.username && <p>输入的用户名：{identity.username}</p>}
            {identity.email && <p>输入的邮箱：{identity.email}</p>}
            <p>仅填写一项时，下单前不会校验用户是否存在。请确认输入是否正确？</p>
            {options && <p>解封金额：¥{options.amount}</p>}
            <p className="text-sm">仅适用于充值注册待启用的账号，解封付款不计入账户余额。</p>
          </div>
        )} />
    </div>
  )
}
