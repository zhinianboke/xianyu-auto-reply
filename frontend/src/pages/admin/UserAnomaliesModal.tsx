/** 异常用户弹窗：全用户余额与流水只读核对，异常类型来自后端字典。 */
import { useRef, useState, type RefObject } from 'react'
import { AlertTriangle, Loader2, RefreshCw } from 'lucide-react'
import { getUserAnomalies, type UserAnomalyPage } from '@/api/userAnomalies'
import { Pager } from '@/components/common/Pager'
import { SiteMessageDialog } from '@/components/common/SiteMessageDialog'
import { useAdminQueryPage } from '@/components/common/useAdminQueryPage'
import { selectAdminUserId, useAuthStore } from '@/store/authStore'
import { formatBeijingDateTime } from '@/utils/date'

const initialFilters = () => ({})
const fetchAnomalies = (page: number, size: number) => getUserAnomalies(page, size)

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
  const { data, loading, error, load, page, pageSize } = useAdminQueryPage<UserAnomalyPage, Record<string, never>>(
    fetchAnomalies, initialFilters, '异常用户检查',
  )
  const result = error ? null : data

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
        <div className="flex min-h-0 flex-1 flex-col gap-3 p-3 sm:p-5">
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-sm text-slate-600 dark:text-slate-300">
              {result ? `已检查 ${result.checked_users} 个用户，发现 ${result.total} 个异常用户` : '检查所有用户的余额与全部历史流水'}
            </p>
            <button type="button" className="btn-ios-primary btn-sm ml-auto" disabled={loading} onClick={() => load(1, pageSize, {})}>
              {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}重新检查
            </button>
          </div>
          <p id="user-anomalies-rules" className="text-xs text-slate-500 dark:text-slate-400">
            检查规则：当前余额与全部流水收入减支出、手续费的净额精确比较。每次翻页或重新检查均核对所有用户，不受页面查询条件影响。
          </p>
          {result && <p className="text-xs text-slate-500 dark:text-slate-400">
            检查时间（北京时间）：{formatBeijingDateTime(result.checked_at)} · 异常类型：{result.types.map(type => type.label).join('、')}
          </p>}
          {error && <p role="alert" className="rounded-md bg-red-50 p-3 text-sm text-red-700 dark:bg-red-900/20 dark:text-red-300">{error}</p>}
          <div className="relative flex min-h-0 flex-1 overflow-hidden rounded-lg border border-slate-200 dark:border-slate-700">
            <div className="table-scroll">
              <table className="table-ios whitespace-nowrap">
                <thead><tr><th>用户名</th><th>邮箱</th><th>异常类型</th><th>当前余额</th><th>流水计算余额</th><th>差额（余额−流水）</th><th>收入合计</th><th>支出合计</th><th>手续费合计</th><th>流水条数</th></tr></thead>
                <tbody>
                  {result?.items.map(item => <tr key={item.user_id}>
                    <td className="font-medium">{item.username}</td><td>{item.email || '-'}</td>
                    <td><span className="badge-warning">{item.anomaly_type_label}</span></td>
                    <td className="tabular-nums">¥{item.balance}</td><td className="tabular-nums">¥{item.flow_balance}</td>
                    <td className="tabular-nums text-red-600 dark:text-red-400">¥{item.difference}</td>
                    <td className="tabular-nums">¥{item.total_income}</td><td className="tabular-nums">¥{item.total_expense}</td>
                    <td className="tabular-nums">¥{item.total_fee}</td><td>{item.flow_count}</td>
                  </tr>)}
                  {!loading && !error && result && result.items.length === 0 && <tr><td colSpan={10}>
                    <div className="flex flex-col items-center gap-2 py-10 text-slate-500 dark:text-slate-400">
                      <AlertTriangle className="h-10 w-10 text-slate-300 dark:text-slate-600" />
                      <p>{result.total === 0 ? '检查完成，未发现余额与流水不匹配的用户' : '当前页暂无异常用户，请返回上一页或重新检查'}</p>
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
            onPageChange={next => load(next, pageSize, {})} onPageSizeChange={size => load(1, size, {})} />
        </div>
      </div>
    </SiteMessageDialog>
  )
}
