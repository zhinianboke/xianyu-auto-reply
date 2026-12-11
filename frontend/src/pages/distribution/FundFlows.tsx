/**
 * 资金流水页面
 * 
 * 功能：展示当前用户的资金流水记录，管理员可查看所有用户的流水
 * 支持按流水类型（触发场景）、收支类型、用户名、描述筛选和后端分页、指定页跳转
 */
import { useState } from 'react'
import { RefreshCw, Wallet } from 'lucide-react'
import { useAuthStore } from '@/store/authStore'
import { Loading } from '@/components/common/Loading'
import { Pager } from '@/components/common/Pager'
import { EMPTY_FUND_FLOW_FILTERS, submitFundFlowSearchOnEnter, useFundFlows, type FundFlowFilters } from '../personalSettings/useFundFlows'

export function FundFlows() {
  const isAdmin = useAuthStore(state => Boolean(state.user?.is_admin))
  const { data, types, scenes, page, pageSize, loading, error, load: loadData, tableScrollRef } = useFundFlows(true, 'distribution')
  const flows = data?.list ?? []
  const [flowType, setFlowType] = useState('')
  const [scene, setScene] = useState('')
  // 用户名查询草稿（仅管理员使用）
  const [username, setUsername] = useState('')
  const [description, setDescription] = useState('')
  const [appliedFilters, setAppliedFilters] = useState<FundFlowFilters>(EMPTY_FUND_FLOW_FILTERS)
  const hasAppliedFilters = Boolean(appliedFilters.scene || appliedFilters.flowType || appliedFilters.username || appliedFilters.description)

  // 查询：以当前选中的条件回到第 1 页
  const handleSearch = () => {
    if (loading) return
    const filters = {
      flowType,
      scene,
      username: username.trim(),
      description: description.trim(),
    }
    setAppliedFilters(filters)
    loadData(1, pageSize, filters)
  }

  // 重置：清空所有筛选并以空值重新查询第 1 页
  const handleReset = () => {
    if (loading) return
    setFlowType('')
    setScene('')
    setUsername('')
    setDescription('')
    setAppliedFilters(EMPTY_FUND_FLOW_FILTERS)
    loadData(1, pageSize, EMPTY_FUND_FLOW_FILTERS)
  }

  // 分页切换
  const handlePageChange = (newPage: number) => {
    if (loading || !data || newPage < 1 || newPage > data.total_pages) return
    loadData(newPage, pageSize, appliedFilters)
  }

  const handlePageSizeChange = (newSize: number) => {
    if (loading) return
    loadData(1, newSize, appliedFilters)
  }

  return (
    <div className="space-y-4">
      {/* 页头 */}
      <div className="page-header flex-between flex-wrap gap-4">
        <div>
          <h1 className="page-title">资金流水</h1>
          <p className="page-description">查看资金变动明细记录</p>
        </div>
        <button onClick={() => loadData(page, pageSize, appliedFilters)} disabled={loading} className="btn-ios-secondary">
          <RefreshCw className="w-4 h-4" />
          刷新
        </button>
      </div>

      {/* 筛选 */}
      <div className="vben-card">
        <div className="vben-card-body">
          <div className="flex flex-wrap items-end gap-4">
            <label className="flex items-center gap-2 text-sm text-gray-600 dark:text-gray-400">
              流水类型：
              <select value={scene} onChange={event => setScene(event.target.value)} className="input-ios w-auto py-1.5 px-3 text-sm">
                <option value="">全部流水类型</option>
                {scenes.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
              </select>
            </label>
            <div className="flex items-center gap-2">
              <span className="text-sm text-gray-600 dark:text-gray-400">类型：</span>
              <select
                aria-label="类型（收支）"
                value={flowType}
                onChange={(e) => setFlowType(e.target.value)}
                className="input-ios w-auto py-1.5 px-3 text-sm"
              >
                <option value="">全部</option>
                {types.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
              </select>
            </div>
            {isAdmin && (
              <div className="flex items-center gap-2">
                <span className="text-sm text-gray-600 dark:text-gray-400">用户名：</span>
                <input
                  type="text"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  onKeyDown={event => submitFundFlowSearchOnEnter(event, handleSearch)}
                  placeholder="按用户名筛选"
                  className="input-ios w-auto py-1.5 px-3 text-sm"
                />
              </div>
            )}
            <div className="flex items-center gap-2">
              <span className="text-sm text-gray-600 dark:text-gray-400">描述：</span>
              <input
                type="text"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                onKeyDown={event => submitFundFlowSearchOnEnter(event, handleSearch)}
                maxLength={500}
                placeholder="按描述模糊查询"
                className="input-ios w-auto py-1.5 px-3 text-sm"
              />
            </div>
            <div className="ml-auto flex items-center gap-2">
              <button onClick={handleSearch} disabled={loading} className="btn-ios-primary">
                查询
              </button>
              {hasAppliedFilters && (
                <button onClick={handleReset} disabled={loading} className="btn-ios-secondary text-red-500">
                  重置
                </button>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* 表格 */}
      <div className="vben-card flex min-h-0 flex-col">
        <div className="vben-card-body flex min-h-0 flex-1 flex-col p-0">
          {error && (
            <p role="alert" className="m-3 rounded-md bg-red-50 p-3 text-sm text-red-700 dark:bg-red-900/20 dark:text-red-300">
              {error} · 点击「刷新」重试第 {page} 页（每页 {pageSize} 条）。
            </p>
          )}
          <div className="relative h-[60vh] min-h-[320px] max-h-[720px]">
            <div ref={tableScrollRef} className="table-scroll h-full">
              <table className="table-ios">
                <thead>
                  <tr>
                    <th className="whitespace-nowrap">ID</th>
                    <th className="whitespace-nowrap">用户</th>
                    <th className="whitespace-nowrap">流水类型</th>
                    <th className="whitespace-nowrap">类型</th>
                    <th className="whitespace-nowrap">发生额</th>
                    <th className="whitespace-nowrap">发生前余额</th>
                    <th className="whitespace-nowrap">发生后余额</th>
                    <th className="whitespace-nowrap">关联订单</th>
                    <th className="whitespace-nowrap">上游交易号</th>
                    <th className="whitespace-nowrap">关联对接记录</th>
                    <th className="whitespace-nowrap">描述</th>
                    <th className="whitespace-nowrap">发生时间</th>
                  </tr>
                </thead>
                <tbody>
                  {!loading && data && flows.length === 0 ? (
                    <tr>
                      <td colSpan={12}>
                        <div className="empty-state py-8">
                          <Wallet className="empty-state-icon" />
                          <p className="text-gray-500">{hasAppliedFilters ? '未找到符合查询条件的流水' : '暂无资金流水记录'}</p>
                        </div>
                      </td>
                    </tr>
                  ) : (
                    flows.map(flow => (
                      <tr key={flow.id}>
                        <td className="text-sm text-gray-500">{flow.id}</td>
                        <td className="text-sm text-gray-700 dark:text-gray-300 whitespace-nowrap">
                          {flow.username || '-'}
                        </td>
                        <td className="whitespace-nowrap text-sm text-gray-600 dark:text-gray-400">{flow.scene_label}</td>
                        <td>
                          <span className={`inline-block px-2 py-0.5 rounded text-xs font-medium ${
                            flow.type === 'income'
                              ? 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400'
                              : flow.type === 'fee'
                              ? 'bg-orange-100 text-orange-700 dark:bg-orange-900/30 dark:text-orange-400'
                              : 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400'
                          }`}>
                            {flow.type_label}
                          </span>
                        </td>
                        <td className="text-sm font-medium">
                          <span className={flow.type === 'income' ? 'text-green-600' : flow.type === 'fee' ? 'text-orange-600' : 'text-red-600'}>
                            {flow.type === 'income' ? '+' : '-'}{flow.amount}
                          </span>
                        </td>
                        <td className="text-sm text-gray-600 dark:text-gray-400">
                          ¥{flow.balance_before}
                        </td>
                        <td className="text-sm text-gray-600 dark:text-gray-400">
                          ¥{flow.balance_after}
                        </td>
                        <td className="text-sm text-gray-500">
                          {flow.order_id || '-'}
                        </td>
                        <td className="max-w-[240px] break-all">{flow.trade_no}</td>
                        <td className="text-sm text-gray-500">
                          {flow.dock_record_id || '-'}
                        </td>
                        <td className="max-w-[200px]" title={flow.description || ''}>
                          <span className="text-sm text-gray-500 truncate block">
                            {flow.description || '-'}
                          </span>
                        </td>
                        <td className="text-sm text-gray-500 whitespace-nowrap">
                          {flow.created_at
                            ? new Date(flow.created_at).toLocaleString('zh-CN')
                            : '-'}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
            {loading && (
              <div role="status" className="absolute inset-0 z-10 flex items-center justify-center bg-white/80 dark:bg-slate-900/80">
                <Loading text="加载中..." />
              </div>
            )}
          </div>

          {/* 公共分页：页码点击、首页/尾页和指定页跳转均保留已查询条件 */}
          {data && (
            <Pager
              page={data.page}
              pageSize={data.page_size}
              total={data.total}
              totalPages={data.total_pages}
              loading={loading}
              onPageChange={handlePageChange}
              onPageSizeChange={handlePageSizeChange}
            />
          )}
        </div>
      </div>
    </div>
  )
}
