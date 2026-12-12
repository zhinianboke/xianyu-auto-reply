/**
 * 个人及用户管理资金流水弹窗
 *
 * 功能：复用个人设置与管理员用户管理弹窗，展示当前用户或指定用户的真实流水
 * 支持流水类型（触发场景）、收支类型、描述筛选和后端分页、指定页跳转
 */
import { useState, useEffect, useLayoutEffect, useRef } from 'react'
import { Loader2, RefreshCw, Wallet } from 'lucide-react'
import { Pager } from '@/components/common/Pager'
import { formatBeijingDateTime } from '@/utils/date'
import type { User } from '@/types'
import { EMPTY_FUND_FLOW_FILTERS, submitFundFlowSearchOnEnter, useFundFlows, type FundFlowFilters } from './useFundFlows'

const EMPTY_FILTERS = EMPTY_FUND_FLOW_FILTERS
const MONEY_CELL = 'text-right !whitespace-normal [overflow-wrap:anywhere]'

interface Props {
  visible: boolean
  onClose: () => void
  /** 用户管理传入目标；个人入口不传，仍只查询当前登录用户。 */
  user?: Pick<User, 'user_id' | 'username'>
}

export function FundFlowModal({ visible, onClose, user }: Props) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const closeButtonRef = useRef<HTMLButtonElement>(null)
  const { data, types, scenes, page, pageSize, loading, error, load: loadData, tableScrollRef } = useFundFlows(visible, user ? 'user' : 'self', user?.user_id)
  const flows = data?.list ?? []
  const title = user ? `资金流水 · ${user.username}` : '资金流水'
  const [flowType, setFlowType] = useState('')
  const [scene, setScene] = useState('')
  const [description, setDescription] = useState('')
  const [appliedFilters, setAppliedFilters] = useState<FundFlowFilters>(EMPTY_FILTERS)

  // 原生模态层阻止 Tab 和点击进入背景；关闭时由浏览器恢复到触发按钮。
  useLayoutEffect(() => {
    const dialog = dialogRef.current
    if (!visible || !dialog) return
    dialog.showModal()
    closeButtonRef.current?.focus()
    return () => { if (dialog.open) dialog.close() }
  }, [visible])

  // 打开或切换用户时清空草稿，数据加载及过期响应保护由公共 hook 处理。
  useEffect(() => {
    if (visible) {
      setFlowType('')
      setScene('')
      setDescription('')
      setAppliedFilters(EMPTY_FILTERS)
    }
  }, [visible, user?.user_id])

  // 类型筛选仅更新查询草稿
  const handleTypeChange = (type: string) => {
    setFlowType(type)
  }

  // 查询：提交当前筛选条件并回到第 1 页
  const handleSearch = () => {
    if (loading) return
    const filters = {
      flowType,
      scene,
      description: description.trim(),
    }
    setAppliedFilters(filters)
    loadData(1, pageSize, filters)
  }

  // 重置筛选条件并重新查询
  const handleReset = () => {
    if (loading) return
    setFlowType('')
    setScene('')
    setDescription('')
    setAppliedFilters(EMPTY_FILTERS)
    loadData(1, pageSize, EMPTY_FILTERS)
  }

  // 分页
  const handlePageChange = (newPage: number) => {
    if (loading || !data || newPage < 1 || newPage > data.total_pages) return
    loadData(newPage, pageSize, appliedFilters)
  }

  const handlePageSizeChange = (newSize: number) => {
    if (loading) return
    loadData(1, newSize, appliedFilters)
  }

  if (!visible) return null

  return (
    <dialog
      ref={dialogRef}
      aria-modal="true"
      aria-labelledby="fund-flow-modal-title"
      onCancel={event => event.preventDefault()}
      className="fixed inset-0 m-auto h-[calc(100dvh-1rem)] w-[calc(100%-1rem)] max-w-[88rem] overflow-hidden rounded-lg bg-white p-0 text-inherit shadow-2xl backdrop:bg-black/50 dark:bg-slate-900 sm:h-[calc(100dvh-2rem)] sm:w-[calc(100%-2rem)] lg:h-[85dvh]"
    >
      <div className="flex h-full min-w-0 flex-col overflow-y-auto overflow-x-hidden p-3 sm:p-4">
        {/* 弹窗头部 */}
        <div className="mb-4 flex shrink-0 items-center justify-between gap-3">
          <div className="min-w-0 flex-1">
            <h3 id="fund-flow-modal-title" title={title} className="truncate text-lg font-semibold text-slate-900 dark:text-slate-100">{title}</h3>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              查看资金变动明细<span className="xl:hidden">，窄屏可横向滚动查看全部列</span>
            </p>
          </div>
          <div className="shrink-0">
            <button
              ref={closeButtonRef}
              type="button"
              onClick={() => {
                // 在 React 移除节点前关闭，让浏览器把焦点还给触发按钮。
                dialogRef.current?.close()
                onClose()
              }}
              className="btn-ios-secondary btn-sm shrink-0"
              title="关闭"
            >
              关闭
            </button>
          </div>
        </div>

        {/* 筛选 */}
        <div className="mb-4 flex shrink-0 flex-wrap items-end gap-4">
          <label className="flex flex-col gap-1 text-sm text-slate-600 dark:text-slate-400">
            流水类型
            <select value={scene} onChange={event => setScene(event.target.value)} className="input-ios w-auto py-1.5 px-3 text-sm">
              <option value="">全部流水类型</option>
              {scenes.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
          </label>
          <select
            aria-label="类型（收支）"
            value={flowType}
            onChange={(e) => handleTypeChange(e.target.value)}
            className="input-ios w-auto py-1.5 px-3 text-sm"
          >
            <option value="">全部类型（收支）</option>
            {types.map(option => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </select>
          <input
            type="text"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            onKeyDown={event => submitFundFlowSearchOnEnter(event, handleSearch)}
            maxLength={500}
            placeholder="按描述模糊查询"
            className="input-ios min-w-0 flex-1 py-1.5 px-3 text-sm sm:max-w-64"
          />
          <div className="ml-auto flex items-center gap-2">
            <button onClick={handleSearch} className="btn-ios-primary text-sm" disabled={loading}>
              查询
            </button>
            {(appliedFilters.scene || appliedFilters.flowType || appliedFilters.description) && (
              <button onClick={handleReset} className="btn-ios-secondary text-sm text-red-500" disabled={loading}>
                重置
              </button>
            )}
            <button
              onClick={() => loadData(page, pageSize, appliedFilters)}
              className="btn-ios-secondary text-sm"
              disabled={loading}
            >
              <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
              刷新
            </button>
          </div>
        </div>

        {error && <p role="alert" className="mb-3 rounded-md bg-red-50 p-3 text-sm text-red-700 dark:bg-red-900/20 dark:text-red-300">{error}</p>}
        {/* 表格 */}
        <div className="relative min-h-32 flex-1 overflow-hidden rounded-lg border border-slate-200 dark:border-slate-700">
          <div
            ref={tableScrollRef}
            className="table-scroll scrollbar-visible h-full focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[rgb(var(--color-primary))]"
            role="region"
            aria-label="资金流水明细"
            tabIndex={0}
          >
            <table className="table-ios table-fixed !min-w-[66rem] tabular-nums xl:!min-w-[75rem] [&_td]:align-top">
              {/* 固定关键列宽，描述使用剩余空间；长文本不能挤压相邻列。 */}
              <colgroup>
                <col className="w-28 xl:w-36" />
                <col className="w-[5.5rem] xl:w-24" />
                <col className="w-28 xl:w-32" />
                <col className="w-28 xl:w-32" />
                <col className="w-28 xl:w-32" />
                <col className="w-52 xl:w-60" />
                <col />
                <col className="w-44 xl:w-48" />
              </colgroup>
              <thead className="dark:!bg-slate-800">
                <tr>
                  <th scope="col">流水类型</th>
                  <th scope="col">收支类型</th>
                  <th scope="col" className="!text-right">发生额</th>
                  <th scope="col" className="!text-right">发生前余额</th>
                  <th scope="col" className="!text-right">发生后余额</th>
                  <th scope="col">上游交易号</th>
                  <th scope="col">描述</th>
                  <th scope="col">发生时间（北京时间）</th>
                </tr>
              </thead>
              <tbody>
                {flows.map(flow => {
                  const isIncome = flow.type === 'income'
                  const isFee = flow.type === 'fee'
                  const badge = isIncome ? 'badge-success' : isFee ? 'badge-warning' : 'badge-danger'
                  const amountColor = isIncome ? 'text-green-700 dark:text-green-400' : isFee
                    ? 'text-amber-700 dark:text-amber-400' : 'text-red-700 dark:text-red-400'
                  return (
                    <tr key={flow.id}>
                      <td className="!whitespace-normal [overflow-wrap:anywhere] font-medium">{flow.scene_label}</td>
                      <td><span className={`${badge} max-w-full whitespace-normal [overflow-wrap:anywhere]`}>{flow.type_label}</span></td>
                      <td className={MONEY_CELL}><span className={`font-semibold ${amountColor}`}>{isIncome ? '+' : '-'}{flow.amount}</span></td>
                      <td className={MONEY_CELL}>¥{flow.balance_before}</td>
                      <td className={MONEY_CELL}>¥{flow.balance_after}</td>
                      <td className="!whitespace-normal [overflow-wrap:anywhere] text-xs">{flow.trade_no || '-'}</td>
                      <td className="!whitespace-pre-wrap [overflow-wrap:anywhere]">{flow.description || '-'}</td>
                      <td className="whitespace-nowrap">{formatBeijingDateTime(flow.created_at)}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            {!loading && data && flows.length === 0 && (
              <div className="empty-state sticky left-0 px-3 !py-8">
                <Wallet className="empty-state-icon !h-12 !w-12 dark:!text-slate-600" aria-hidden="true" />
                <p className="text-slate-500 dark:text-slate-400">{appliedFilters.scene || appliedFilters.flowType || appliedFilters.description ? '未找到符合查询条件的流水' : '暂无资金流水记录'}</p>
              </div>
            )}
          </div>
          {loading && <div role="status" className="absolute inset-0 z-10 flex items-center justify-center gap-2 bg-white/80 dark:bg-slate-900/80">
            <Loader2 className="h-6 w-6 animate-spin text-[rgb(var(--color-primary))]" /><span className="text-sm text-slate-600 dark:text-slate-300">加载中...</span>
          </div>}
        </div>

        {/* 公共分页：页码点击和指定页跳转均保留已查询条件 */}
        <div className="mt-4 shrink-0">
          {error ? (
            <p className="text-sm text-slate-600 dark:text-slate-300">查询失败，点击「刷新」重试第 {page} 页（每页 {pageSize} 条）。</p>
          ) : data && (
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
    </dialog>
  )
}
