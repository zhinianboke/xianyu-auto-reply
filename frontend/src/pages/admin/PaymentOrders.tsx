/** 管理员付款订单页面：默认北京时间当天，查询后应用条件，所有订单状态只读展示。 */
import { useEffect, useState } from 'react'
import { CreditCard, RefreshCw, Search } from 'lucide-react'
import { getPaymentOrders, type PaymentOrderFilters } from '@/api/paymentOrders'
import { Loading } from '@/components/common/Loading'
import { Pager } from '@/components/common/Pager'
import { useAdminQueryPage } from '@/components/common/useAdminQueryPage'
import { useViewportContentHeight } from '@/components/common/useViewportContentHeight'
import { formatBeijingDateTime, getBeijingTodayDateRange } from '@/utils/date'

/** 每次进入页面重新取得北京时间当天；不依赖浏览器所在时区。 */
const defaultFilters = (): PaymentOrderFilters => getBeijingTodayDateRange()

export function PaymentOrders() {
  const { data, filters, loading, error, load, isCurrentSession, page, pageSize } =
    useAdminQueryPage(getPaymentOrders, defaultFilters, '付款订单')
  const [draft, setDraft] = useState<PaymentOrderFilters>(defaultFilters)
  const { containerRef, height } = useViewportContentHeight<HTMLDivElement>()
  useEffect(() => { setDraft(defaultFilters()) }, [isCurrentSession])
  const dictionaries = data?.dictionaries || {}
  const label = (type: string, value: string | null) =>
    dictionaries[type]?.find((option) => option.value === value)?.label || '-'
  const hasFilters = Object.values(filters).some(Boolean)
  const canReset = hasFilters || Object.values(draft).some(Boolean)

  return <div ref={containerRef} style={{ height }} className="relative flex min-h-0 flex-col gap-4 overflow-hidden" aria-busy={loading}>
    {loading && <div role="status" className="absolute inset-0 z-20 flex items-center justify-center rounded-lg bg-white/80 dark:bg-slate-900/80"><Loading text="正在查询付款订单…" /></div>}
    <div className="max-h-[50%] min-h-0 shrink-0 space-y-4 overflow-y-auto">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div><nav aria-label="面包屑" className="mb-1 text-xs text-slate-500 dark:text-slate-400">管理员 / 付款订单</nav>
          <h1 className="page-title">付款订单</h1>
          <p className="page-description">查询余额充值、广告付款与自助解封订单，日期按创建时间筛选，时间为北京时间。</p></div>
        <button type="button" className="btn-ios-secondary" disabled={loading} onClick={() => load(page, pageSize, filters)}><RefreshCw className="h-4 w-4" />刷新</button>
      </div>
      <section className="vben-card"><div className="vben-card-body">
        <form className="flex flex-wrap items-end gap-4" onSubmit={(event) => { event.preventDefault(); load(1, pageSize, { ...draft, keyword: draft.keyword?.trim() }) }}>
          <div className="input-group min-w-[180px] flex-1"><label htmlFor="payment-keyword" className="input-label">关键字</label>
            <input id="payment-keyword" className="input-ios" placeholder="订单号 / 交易号 / 用户名 / 邮箱" maxLength={255} value={draft.keyword || ''} onChange={(event) => setDraft({ ...draft, keyword: event.target.value })} /></div>
          {([
            ['order_type', '订单类型', 'payment_order_type'], ['channel', '支付渠道', 'payment_channel'],
            ['pay_type', '码支付方式', 'zzcode_pay_type'], ['status', '支付状态', 'payment_order_status'],
          ] as const).map(([field, title, type]) => <div className="input-group" key={field}>
            <label htmlFor={`payment-${field}`} className="input-label">{title}</label>
            <select id={`payment-${field}`} className="input-ios" value={draft[field] || ''} onChange={(event) => setDraft({ ...draft, [field]: event.target.value })}>
              <option value="">全部</option>{dictionaries[type]?.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select></div>)}
          {([['start_date', '开始日期'], ['end_date', '结束日期']] as const).map(([field, title]) => <div className="input-group" key={field}>
            <label htmlFor={`payment-${field}`} className="input-label">{title}</label>
            <input id={`payment-${field}`} type="date" className="input-ios [color-scheme:light] dark:[color-scheme:dark]" value={draft[field] || ''} onChange={(event) => setDraft({ ...draft, [field]: event.target.value })} />
          </div>)}
          <div className="ml-auto flex gap-3"><button type="submit" className="btn-ios-primary" disabled={loading}><Search className="h-4 w-4" />查询</button>
            {canReset && <button type="button" className="btn-ios-secondary" disabled={loading} onClick={() => { setDraft({}); load(1, pageSize, {}) }}>重置</button>}</div>
        </form>
      </div></section>
    </div>
    <section className="vben-card flex min-h-0 flex-1 flex-col overflow-hidden">
      <div className="vben-card-header"><h2 className="vben-card-title"><CreditCard className="h-4 w-4" />付款记录</h2>
        {data && !error && <span className="badge-primary">{data.total} 条记录</span>}</div>
      <div className="table-scroll"><table className="table-ios"><thead><tr>
        <th>订单号</th><th>上游交易号</th><th>用户名</th><th>邮箱</th><th>订单类型</th><th>支付渠道</th><th>码支付方式</th><th>金额（元）</th><th>支付状态</th><th>创建时间</th><th>支付时间</th>
      </tr></thead><tbody>
        {error || !data || !data.items.length ? <tr><td colSpan={11} className="py-10 text-center text-slate-500 dark:text-slate-400">
          <CreditCard className="mx-auto mb-2 h-8 w-8 text-slate-300 dark:text-slate-600" />{error || (!data ? '付款订单尚未加载' : hasFilters ? '未找到符合条件的付款订单' : '暂无付款订单')}
        </td></tr> : data.items.map((order) => <tr key={order.order_no}>
          <td className="max-w-[240px] break-all">{order.order_no}</td><td className="max-w-[240px] break-all">{order.trade_no || '-'}</td>
          <td className="max-w-[180px] break-all">{order.username || '-'}</td><td className="max-w-[240px] break-all">{order.email || '-'}</td>
          <td className="whitespace-nowrap">{label('payment_order_type', order.order_type)}</td><td className="whitespace-nowrap">{label('payment_channel', order.channel)}</td>
          <td className="whitespace-nowrap">{label('zzcode_pay_type', order.pay_type)}</td><td className="whitespace-nowrap">{order.amount}</td>
          <td className="whitespace-nowrap"><span className={order.status === 'paid' ? 'badge-success' : order.status === 'failed' ? 'badge-danger' : order.status === 'pending' ? 'badge-warning' : 'badge-gray'}>{label('payment_order_status', order.status)}</span></td>
          <td className="whitespace-nowrap">{formatBeijingDateTime(order.created_at)}</td><td className="whitespace-nowrap">{formatBeijingDateTime(order.paid_at)}</td>
        </tr>)}
      </tbody></table></div>
      {data && !error && <div className="max-h-[50%] shrink-0 overflow-y-auto"><Pager page={data.page} pageSize={data.page_size} total={data.total} totalPages={data.pages} loading={loading}
        onPageChange={(next) => load(next, pageSize, filters)} onPageSizeChange={(size) => load(1, size, filters)} /></div>}
    </section>
  </div>
}
