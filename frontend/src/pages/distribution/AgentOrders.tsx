/**
 * 代理订单页面
 * 
 * 两个TAB：
 * 1. 我的代理订单 - 我作为分销商，使用对接卡券发货产生的订单
 * 2. 代理我的订单 - 别人使用我的卡券发货产生的订单
 */
import { useEffect, useState } from 'react'
import { RefreshCw, ShoppingCart, Eye } from 'lucide-react'
import { getMyAgentOrders, getUpstreamAgentOrders, normalizeAgentOrderNo, type AgentOrderListResponse } from '@/api/agentOrders'
import { Loading } from '@/components/common/Loading'
import { Pager } from '@/components/common/Pager'
import { useUIStore } from '@/store/uiStore'
import { useAuthStore } from '@/store/authStore'
import { getApiErrorMessage } from '@/utils/apiError'
import { AgentOrderDetailModal } from './AgentOrderDetailModal'

/** 状态中文映射 */
const STATUS_MAP: Record<string, { label: string; className: string }> = {
  delivered: {
    label: '已发货',
    className: 'bg-blue-100 text-blue-700 dark:bg-blue-900/30 dark:text-blue-400',
  },
  settled: {
    label: '已结算',
    className: 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400',
  },
  failed: {
    label: '失败',
    className: 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400',
  },
}

/** 对接层级映射 */
const DOCK_LEVEL_MAP: Record<number, string> = {
  1: '一级对接',
  2: '二级对接',
}

/** 来源映射 */
const SOURCE_MAP: Record<string, { label: string; className: string }> = {
  pickup: {
    label: '提货',
    className: 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-400',
  },
  order: {
    label: '闲鱼订单',
    className: 'bg-slate-100 text-slate-600 dark:bg-slate-700/50 dark:text-slate-300',
  },
}

type TabKey = 'my' | 'upstream'

interface OrderFilters { status: string; orderNo: string }
interface OrderQuery { tab: TabKey; page: number; pageSize: number; filters: OrderFilters }
type LoadResult =
  | { query: OrderQuery; data: AgentOrderListResponse }
  | { query: OrderQuery; error: string }

const EMPTY_FILTERS: OrderFilters = { status: '', orderNo: '' }

export function AgentOrders() {
  const { user, authRevision } = useAuthStore()
  const isAdmin = Boolean(user?.is_admin)
  return <AgentOrdersList key={`${authRevision}:${user?.user_id}:${isAdmin}`} isAdmin={isAdmin} />
}

function AgentOrdersList({ isAdmin }: { isAdmin: boolean }) {
  const addToast = useUIStore(state => state.addToast)
  const [draft, setDraft] = useState(EMPTY_FILTERS)
  const [query, setQuery] = useState<OrderQuery>({ tab: 'my', page: 1, pageSize: 20, filters: EMPTY_FILTERS })
  const [result, setResult] = useState<LoadResult | null>(null)
  const [detailOrderId, setDetailOrderId] = useState<number | null>(null)
  const { tab: activeTab, page, pageSize, filters } = query
  const current = result?.query === query ? result : null
  const loading = current === null
  const data = current && 'data' in current ? current.data : null
  const error = current && 'error' in current ? current.error : ''
  const hasFilters = Boolean(filters.status || filters.orderNo)

  useEffect(() => {
    const controller = new AbortController()
    const fetchOrders = query.tab === 'my' ? getMyAgentOrders : getUpstreamAgentOrders
    const reportFailure = (message: string) => {
      if (controller.signal.aborted) return
      setResult({ query, error: message })
      addToast({ type: 'error', message })
    }
    void fetchOrders(query.page, query.pageSize, query.filters.status, query.filters.orderNo, controller.signal).then(
      (response) => {
        if (controller.signal.aborted) return
        if (!response?.success) {
          reportFailure(response?.message || '加载代理订单失败')
          return
        }
        const pageData = response.data
        if (!pageData || !Array.isArray(pageData.list)
          || !Number.isSafeInteger(pageData.total) || pageData.total < 0
          || pageData.page !== query.page || pageData.page_size !== query.pageSize
          || pageData.total_pages !== Math.ceil(pageData.total / query.pageSize)) {
          reportFailure('代理订单列表响应不完整或分页信息无效，请刷新重试')
          return
        }
        if (query.filters.orderNo && pageData.order_no !== query.filters.orderNo) {
          reportFailure('结果未按订单号筛选，请更新后端服务后重试')
          return
        }
        const lastPage = Math.max(1, pageData.total_pages)
        if (query.page > lastPage) {
          // 订单变化后旧页码可能已失效；用已生效的条件重新查询有效页。
          setQuery(active => active === query ? { ...active, page: lastPage } : active)
          return
        }
        setResult({ query, data: pageData })
      },
      (reason: unknown) => reportFailure(getApiErrorMessage(reason, '加载代理订单失败')),
    )
    // 切换页签、查询或登录身份时，旧请求不得覆盖当前列表。
    return () => controller.abort()
  }, [query, addToast])

  const handleTabChange = (tab: TabKey) => {
    if (tab === activeTab) return
    setDraft(EMPTY_FILTERS)
    setDetailOrderId(null)
    setQuery({ tab, page: 1, pageSize, filters: EMPTY_FILTERS })
  }

  const handleReset = () => {
    setDraft(EMPTY_FILTERS)
    setQuery({ ...query, page: 1, filters: EMPTY_FILTERS })
  }

  // 利润颜色
  const profitColor = (profit: string) => {
    const val = parseFloat(profit)
    if (val > 0) return 'text-green-600 dark:text-green-400'
    if (val < 0) return 'text-red-600 dark:text-red-400'
    return 'text-gray-500'
  }

  return (
    <div className="space-y-4">
      {/* 页头 */}
      <div className="page-header flex-between flex-wrap gap-4">
        <div>
          <h1 className="page-title">代理订单</h1>
          <p className="page-description">查看通过对接卡券发货产生的订单记录</p>
        </div>
        <button type="button" onClick={() => setQuery({ ...query })} disabled={loading} className="btn-ios-secondary">
          <RefreshCw className="w-4 h-4" />
          刷新
        </button>
      </div>

      {/* 列表卡片：TAB + 筛选 + 表格 + 分页，参照账号管理布局 */}
      <div
        className="vben-card flex flex-col"
        style={{ height: 'calc(100vh - 220px)', minHeight: '420px' }}
      >
        {/* 订单关系页签与查询结果总数 */}
        <div className="vben-card-header flex-shrink-0 flex-wrap gap-3">
          <div className="flex items-center gap-4 flex-wrap">
            <div className="flex items-center gap-1 p-1 rounded-lg bg-slate-100 dark:bg-slate-700/60">
              <button
                onClick={() => handleTabChange('my')}
                className={`px-3 py-1.5 rounded-md text-sm font-medium transition-colors ${
                  activeTab === 'my'
                    ? 'bg-white dark:bg-slate-800 text-blue-600 dark:text-blue-400 shadow-sm'
                    : 'text-slate-600 dark:text-slate-300 hover:text-slate-800 dark:hover:text-slate-100'
                }`}
              >
                我代理的订单
              </button>
              <button
                onClick={() => handleTabChange('upstream')}
                className={`px-3 py-1.5 rounded-md text-sm font-medium transition-colors ${
                  activeTab === 'upstream'
                    ? 'bg-white dark:bg-slate-800 text-blue-600 dark:text-blue-400 shadow-sm'
                    : 'text-slate-600 dark:text-slate-300 hover:text-slate-800 dark:hover:text-slate-100'
                }`}
              >
                代理我的订单
              </button>
            </div>
            <span className="badge-primary">{data ? data.total + ' 条记录' : '-'}</span>
          </div>
        </div>

        <form className="vben-card-body flex shrink-0 flex-wrap items-end gap-4" onSubmit={(event) => {
          event.preventDefault()
          if (!loading) setQuery({ ...query, page: 1, filters: { ...draft, orderNo: normalizeAgentOrderNo(draft.orderNo) } })
        }}>
          <div className="input-group w-full sm:w-64">
            <label htmlFor="agent-order-no" className="input-label">订单号</label>
            <input id="agent-order-no" type="text" autoComplete="off"
              className="input-ios" placeholder="请输入完整订单号" value={draft.orderNo}
              onChange={(event) => {
                const orderNo = event.target.value
                setDraft(currentDraft => ({ ...currentDraft, orderNo }))
              }} />
          </div>
          <div className="input-group w-full sm:w-40">
            <label htmlFor="agent-order-status" className="input-label">状态</label>
            <select id="agent-order-status" className="input-ios" value={draft.status}
              onChange={(event) => {
                const status = event.target.value
                setDraft(currentDraft => ({ ...currentDraft, status }))
              }}
            >
              <option value="">全部</option>
              {Object.entries(STATUS_MAP).map(([value, { label }]) =>
                <option key={value} value={value}>{label}</option>)}
            </select>
          </div>
          <div className="ml-auto flex items-center gap-2">
            <button type="submit" disabled={loading} className="btn-ios-primary btn-sm">查询</button>
            {hasFilters && (
              <button type="button" disabled={loading} onClick={handleReset} className="btn-ios-secondary btn-sm">
                重置
              </button>
            )}
          </div>
        </form>

        <div className="relative flex min-h-0 flex-1" aria-busy={loading}>
          <div className="table-scroll">
            <table className="table-ios min-w-[1600px]">
              <thead className="sticky top-0 bg-slate-50 dark:bg-slate-700/50 z-10">
                <tr>
                  <th className="whitespace-nowrap">ID</th>
                  {isAdmin && <th className="whitespace-nowrap">所属用户</th>}
                  <th className="whitespace-nowrap">订单号</th>
                  <th className="whitespace-nowrap">来源</th>
                  <th className="whitespace-nowrap">卡券</th>
                  <th className="whitespace-nowrap">对接名称</th>
                  <th className="whitespace-nowrap">层级</th>
                  {activeTab === 'upstream' && <th className="whitespace-nowrap">分销商</th>}
                  <th className="whitespace-nowrap">售价</th>
                  <th className="whitespace-nowrap">对接价</th>
                  <th className="whitespace-nowrap">手续费</th>
                  <th className="whitespace-nowrap">承担方</th>
                  <th className="whitespace-nowrap">利润</th>
                  <th className="whitespace-nowrap">状态</th>
                  <th className="whitespace-nowrap">发货内容</th>
                  <th className="whitespace-nowrap">时间</th>
                  <th className="whitespace-nowrap sticky right-0 bg-slate-50 dark:bg-slate-800 z-20">操作</th>
                </tr>
              </thead>
              <tbody>
                {data && (data.list.length === 0 ? (
                  <tr>
                    <td colSpan={99}>
                      <div className="empty-state py-12">
                        <ShoppingCart className="empty-state-icon" />
                        <p className="text-slate-500 dark:text-slate-400">
                          {hasFilters ? '未找到符合条件的订单' : activeTab === 'my' ? '暂无代理订单' : '暂无被代理订单'}
                        </p>
                      </div>
                    </td>
                  </tr>
                ) : (
                  data.list.map(order => (
                    <tr key={order.id}>
                      <td className="whitespace-nowrap text-sm text-slate-500 dark:text-slate-400">{order.id}</td>
                      {isAdmin && (
                        <td className="whitespace-nowrap text-sm text-slate-600 dark:text-slate-300 max-w-[160px] truncate" title={(activeTab === 'my' ? order.user_name : order.dealer_name) || ''}>
                          {activeTab === 'my' ? (order.user_name || '-') : (order.dealer_name || '-')}
                        </td>
                      )}
                      <td className="whitespace-nowrap text-sm font-mono text-slate-600 dark:text-slate-300">
                        {order.order_no}
                      </td>
                      <td className="whitespace-nowrap">
                        <span className={`inline-block px-2 py-0.5 rounded text-xs font-medium ${
                          SOURCE_MAP[order.source || 'order']?.className || SOURCE_MAP.order.className
                        }`}>
                          {SOURCE_MAP[order.source || 'order']?.label || '闲鱼订单'}
                        </span>
                      </td>
                      <td className="whitespace-nowrap text-sm text-slate-700 dark:text-slate-200 max-w-[220px] truncate" title={order.card_name || ''}>
                        {order.card_name || '-'}
                      </td>
                      <td className="whitespace-nowrap text-sm text-slate-700 dark:text-slate-200 max-w-[220px] truncate" title={order.dock_name || ''}>
                        {order.dock_name || '-'}
                      </td>
                      <td className="whitespace-nowrap">
                        <span className={`inline-block px-2 py-0.5 rounded text-xs font-medium ${
                          order.dock_level === 1
                            ? 'bg-purple-100 text-purple-700 dark:bg-purple-900/30 dark:text-purple-400'
                            : 'bg-orange-100 text-orange-700 dark:bg-orange-900/30 dark:text-orange-400'
                        }`}>
                          {DOCK_LEVEL_MAP[order.dock_level] || `L${order.dock_level}`}
                        </span>
                      </td>
                      {activeTab === 'upstream' && (
                        <td className="whitespace-nowrap text-sm text-slate-600 dark:text-slate-300 max-w-[160px] truncate" title={order.dealer_name || ''}>
                          {order.dealer_name || '-'}
                        </td>
                      )}
                      <td className="whitespace-nowrap text-sm font-medium text-slate-800 dark:text-slate-100">¥{order.sale_price}</td>
                      <td className="whitespace-nowrap text-sm text-slate-600 dark:text-slate-300">¥{order.dock_price}</td>
                      <td className="whitespace-nowrap text-sm text-orange-600 dark:text-orange-400">
                        {order.fee_amount && order.fee_amount !== '0' ? `¥${order.fee_amount}` : '-'}
                      </td>
                      <td className="whitespace-nowrap text-sm">
                        {order.fee_payer === 'dealer'
                          ? <span className="text-blue-600 dark:text-blue-400">分销商</span>
                          : order.fee_payer === 'distributor'
                            ? <span className="text-purple-600 dark:text-purple-400">货主</span>
                            : <span className="text-slate-400">-</span>}
                      </td>
                      <td className={`whitespace-nowrap text-sm font-medium ${profitColor(order.profit)}`}>
                        ¥{order.profit}
                      </td>
                      <td className="whitespace-nowrap">
                        <span className={`inline-block px-2 py-0.5 rounded text-xs font-medium ${
                          STATUS_MAP[order.status]?.className || 'bg-gray-100 text-gray-600'
                        }`}>
                          {STATUS_MAP[order.status]?.label || order.status}
                        </span>
                      </td>
                      <td className="whitespace-nowrap text-sm text-slate-500 max-w-[220px] truncate" title={order.delivery_content || ''}>
                        {order.delivery_content || '-'}
                      </td>
                      <td className="whitespace-nowrap text-xs text-slate-500">
                        {order.created_at
                          ? new Date(order.created_at).toLocaleString('zh-CN')
                          : '-'}
                      </td>
                      <td className="whitespace-nowrap sticky right-0 bg-white dark:bg-slate-900 z-10">
                        <button
                          onClick={() => setDetailOrderId(order.id)}
                          className="inline-flex items-center gap-1 px-2 py-1 text-xs font-medium text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-900/20 rounded transition-colors"
                          title="查看明细"
                        >
                          <Eye className="w-3.5 h-3.5" />
                          明细
                        </button>
                      </td>
                    </tr>
                  ))
                ))}
              </tbody>
            </table>
          </div>
          {loading && (
            <div role="status" className="absolute inset-0 z-30 flex items-center justify-center bg-white/80 dark:bg-slate-800/80">
              <Loading text="正在加载代理订单…" />
            </div>
          )}
          {error && (
            <div role="alert" className="absolute inset-0 z-30 flex items-center justify-center p-4 text-center text-sm text-red-700 dark:text-red-300">
              {error}
            </div>
          )}
        </div>

        <Pager page={data?.page ?? page} pageSize={data?.page_size ?? pageSize} total={data?.total ?? 0}
          totalPages={data?.total_pages} loading={loading || Boolean(error)}
          onPageChange={(next) => setQuery({ ...query, page: next })}
          onPageSizeChange={(size) => setQuery({ ...query, page: 1, pageSize: size })} />
      </div>
      {/* 明细弹窗 */}
      {detailOrderId !== null && (
        <AgentOrderDetailModal
          orderId={detailOrderId}
          onClose={() => setDetailOrderId(null)}
        />
      )}
    </div>
  )
}
