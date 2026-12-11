/** 异常用户弹窗：余额、流水和提货链接代销订单只读核对，按字典类型筛选。 */
import { useRef, useState, type RefObject } from 'react'
import { AlertTriangle, Loader2, RefreshCw, Search, X } from 'lucide-react'
import { getUserAnomalies, type UserAnomalyPage } from '@/api/userAnomalies'
import { Pager } from '@/components/common/Pager'
import { SiteMessageDialog } from '@/components/common/SiteMessageDialog'
import { useAdminQueryPage } from '@/components/common/useAdminQueryPage'
import { selectAdminUserId, useAuthStore } from '@/store/authStore'
import { formatBeijingDateTime } from '@/utils/date'

interface AnomalyFilters { anomalyType: string }

const initialFilters = (): AnomalyFilters => ({ anomalyType: '' })
const fetchAnomalies = (page: number, size: number, filters: AnomalyFilters) =>
  getUserAnomalies(page, size, filters.anomalyType)

/** 用户管理页的检测入口；权限或管理员身份变化时卸载原弹窗。 */
export function UserAnomalyCheckButton() {
  const adminId = useAuthStore(selectAdminUserId)
  return adminId === null ? null : <UserAnomalyCheckControl key={adminId} />
}

function UserAnomalyCheckControl() {
  const [open, setOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        aria-haspopup="dialog"
        className="btn-ios-secondary"
        onClick={() => setOpen(true)}
      >
        <AlertTriangle className="w-4 h-4" aria-hidden="true" />异常用户检测
      </button>
      {open && <UserAnomaliesModal triggerRef={triggerRef} onClose={() => setOpen(false)} />}
    </>
  )
}

/** 挂载即检查全部用户，加载遮罩覆盖结果，失败时不展示旧结果为本轮成功。 */
function UserAnomaliesModal({ triggerRef, onClose }: { triggerRef: RefObject<HTMLButtonElement>; onClose: () => void }) {
  const closeButtonRef = useRef<HTMLButtonElement>(null)
  const [draftType, setDraftType] = useState('')
  const { data, filters, loading, error, load, page, pageSize } = useAdminQueryPage<UserAnomalyPage, AnomalyFilters>(
    fetchAnomalies, initialFilters, '异常用户检查',
  )
  const result = error || loading ? null : data
  const types = data?.types ?? []
  const resetFilters = () => {
    setDraftType('')
    load(1, pageSize, initialFilters())
  }

  return (
    <SiteMessageDialog
      labelledBy="user-anomalies-title"
      describedBy="user-anomalies-rules"
      initialFocusRef={closeButtonRef}
      returnFocusRef={triggerRef}
      className="!m-auto h-[85dvh] !max-w-6xl !overflow-hidden"
    >
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <div className="modal-header gap-3">
          <h2 id="user-anomalies-title" className="modal-title">异常用户</h2>
          <button ref={closeButtonRef} type="button" className="btn-ios-secondary btn-sm shrink-0" onClick={onClose}>关闭</button>
        </div>
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3 sm:p-5">
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-sm text-slate-600 dark:text-slate-300">
              {result ? (
                <>已检查 {result.checked_users} 个用户，{filters.anomalyType ? '当前类型命中' : '发现'} {result.total} 个异常用户</>
              ) : '检查所有用户的余额、流水和提货链接代销订单'}
            </p>
            <button type="button" className="btn-ios-secondary btn-sm ml-auto" disabled={loading} onClick={() => load(1, pageSize, filters)}>
              {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}重新检查
            </button>
          </div>
          <p id="user-anomalies-rules" className="text-xs text-slate-500 dark:text-slate-400">
            检查规则：余额与流水净额不符；提货链接代销订单的发起人或卡券货主余额不为 0；
            仅在异常类型所列日期有流水（北京时间）且余额不为 0。
            同一用户命中多个类型只计一次。
          </p>
          <form className="flex shrink-0 flex-wrap items-end gap-4" onSubmit={(event) => {
            event.preventDefault()
            load(1, pageSize, { anomalyType: draftType })
          }}>
            <div className="input-group w-full sm:w-72">
              <label htmlFor="user-anomaly-type" className="input-label">异常类型</label>
              <select id="user-anomaly-type" className="input-ios" value={draftType}
                disabled={loading || types.length === 0} onChange={event => setDraftType(event.target.value)}>
                <option value="">全部类型</option>
                {types.map(type => <option key={type.value} value={type.value}>{type.label}</option>)}
              </select>
            </div>
            <div className="ml-auto flex gap-3">
              <button type="submit" className="btn-ios-primary btn-sm" disabled={loading}>
                {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}查询
              </button>
              {filters.anomalyType && <button type="button" className="btn-ios-secondary btn-sm" disabled={loading} onClick={resetFilters}>
                <X className="h-4 w-4" />重置
              </button>}
            </div>
          </form>
          {result && <p className="text-xs text-slate-500 dark:text-slate-400">
            检查时间（北京时间）：{formatBeijingDateTime(result.checked_at)}
          </p>}
          {error && <p role="alert" className="rounded-md bg-red-50 p-3 text-sm text-red-700 dark:bg-red-900/20 dark:text-red-300">{error}</p>}
          <div className="relative flex min-h-[8rem] flex-1 overflow-hidden rounded-lg border border-slate-200 dark:border-slate-700">
            <div className="table-scroll">
              <table className="table-ios whitespace-nowrap">
                <thead><tr><th>用户名</th><th>邮箱</th><th>异常类型</th><th>当前余额</th><th>流水计算余额</th><th>差额（余额−流水）</th><th>收入合计</th><th>支出合计</th><th>手续费合计</th><th>流水条数</th></tr></thead>
                <tbody>
                  {result?.items.map(item => <tr key={item.user_id}>
                    <td className="font-medium">{item.username}</td><td>{item.email || '-'}</td>
                    <td><div className="flex flex-col items-start gap-1">
                      {(item.anomaly_types ?? [{ value: item.anomaly_type, label: item.anomaly_type_label }]).map(type =>
                        <span key={type.value} className="badge-warning">{type.label}</span>)}
                    </div></td>
                    <td className="tabular-nums">¥{item.balance}</td><td className="tabular-nums">¥{item.flow_balance}</td>
                    <td className="tabular-nums text-red-600 dark:text-red-400">¥{item.difference}</td>
                    <td className="tabular-nums">¥{item.total_income}</td><td className="tabular-nums">¥{item.total_expense}</td>
                    <td className="tabular-nums">¥{item.total_fee}</td><td>{item.flow_count}</td>
                  </tr>)}
                  {!loading && !error && result && result.items.length === 0 && <tr><td colSpan={10}>
                    <div className="flex flex-col items-center gap-2 py-10 text-slate-500 dark:text-slate-400">
                      <AlertTriangle className="h-10 w-10 text-slate-300 dark:text-slate-600" />
                      <p>{result.total === 0 ? (filters.anomalyType ? '未发现符合该异常类型的用户' : '检查完成，未发现异常用户') : '当前页暂无异常用户，请返回上一页或重新检查'}</p>
                    </div>
                  </td></tr>}
                </tbody>
              </table>
            </div>
            {loading && <div role="status" className="absolute inset-0 flex items-center justify-center gap-2 bg-white/80 dark:bg-slate-800/85">
              <Loader2 className="h-6 w-6 animate-spin text-[rgb(var(--color-primary))]" />
              <span className="text-sm text-slate-700 dark:text-slate-200">正在检查所有用户…</span>
            </div>}
          </div>
          <Pager page={result?.page ?? page} pageSize={result?.page_size ?? pageSize} total={result?.total ?? 0} loading={loading || !!error}
            onPageChange={next => load(next, pageSize, filters)} onPageSizeChange={size => load(1, size, filters)} />
        </div>
      </div>
    </SiteMessageDialog>
  )
}
