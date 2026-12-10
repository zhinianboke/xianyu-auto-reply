/** 顶栏个人站内信：未读红点、等宽截断标题、10条加载更多和详情弹窗。 */
import { useId, useRef } from 'react'
import { Mail, Loader2, X } from 'lucide-react'
import { useAuthStore } from '@/store/authStore'
import { Loading } from '@/components/common/Loading'
import { SiteMessageDialog } from '@/components/common/SiteMessageDialog'
import { useSiteMessageInbox } from './useSiteMessageInbox'

/** 用户ID变更时重挂载收件箱，禁止保留另一账号的通知和请求状态。 */
export function SiteMessageInbox() {
  const { user, _hasHydrated, isAuthenticated, token } = useAuthStore()
  if (!_hasHydrated || !isAuthenticated || !token || !user) return null
  return <UserSiteMessageInbox key={user.user_id} />
}

/** 接收用户使用个人接口；正文作为文本节点，弹窗只能通过关闭按钮关闭。 */
function UserSiteMessageInbox() {
  const state = useSiteMessageInbox()
  const trigger = useRef<HTMLButtonElement>(null)
  const heading = useId()
  const closeList = () => {
    state.closeList()
    trigger.current?.focus({ preventScroll: true })
  }
  return (
    <div className="relative">
      <button ref={trigger} type="button" onClick={state.toggle} aria-label={state.unreadCount > 0 ? '站内信，有未读消息' : '站内信'}
        aria-expanded={state.open} aria-controls="site-message-dropdown" title={state.statusError || '站内信'}
        className="relative rounded-md p-2 text-slate-500 transition-colors hover:bg-slate-100 hover:text-slate-700 dark:text-slate-400 dark:hover:bg-slate-700 dark:hover:text-slate-200">
        <Mail className="h-5 w-5" />
        {state.unreadCount > 0 && <span data-unread-dot className="absolute right-1.5 top-1.5 h-2 w-2 rounded-full bg-red-500 ring-2 ring-white dark:ring-slate-800" />}
      </button>
      {state.open && <div id="site-message-dropdown" className="fixed left-3 right-3 top-14 z-50 flex w-auto flex-col overflow-hidden rounded-lg border border-slate-200 bg-white shadow-lg dark:border-slate-700 dark:bg-slate-800 sm:absolute sm:left-auto sm:right-0 sm:top-full sm:mt-2 sm:w-72">
        <div className="flex items-center justify-between border-b border-slate-100 px-4 py-3 dark:border-slate-700">
          <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">站内信</h2>
          <button type="button" onClick={closeList} className="btn-ios-ghost btn-sm"><X className="h-4 w-4" />关闭</button>
        </div>
        <div className="relative min-h-[80px] max-h-[min(480px,60dvh)] overflow-y-auto" aria-busy={state.listLoading}>
          {state.items.map((item) => <button type="button" key={item.id} disabled={state.listLoading}
            onClick={() => state.showDetail(item.id)} title={item.title || '标题缺失'}
            className="flex h-10 w-full items-center gap-2 border-b border-slate-100 px-4 text-left text-sm transition-colors hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-700">
            <span className="h-1.5 w-1.5 flex-shrink-0">{!item.is_read && <span className="block h-full w-full rounded-full bg-red-500" />}</span>
            <span className={`block min-w-0 flex-1 truncate ${item.is_read ? 'text-slate-500 dark:text-slate-400' : 'font-medium text-slate-900 dark:text-slate-100'}`}>{item.title || '标题缺失'}</span>
          </button>)}
          {!state.items.length && !state.listLoading && !state.listError && <p className="p-8 text-center text-sm text-slate-500 dark:text-slate-400">暂无站内信</p>}
          {state.listLoading && <div className="absolute inset-0 flex min-h-[80px] items-center justify-center bg-white/80 dark:bg-slate-800/80"><Loading size="sm" text="加载中..." /></div>}
        </div>
        {state.listError && <div role="alert" className="p-3 text-sm text-red-600 dark:text-red-400">
          <p>{state.listError}</p>
          <div className="mt-1 flex flex-wrap gap-2">
            <button type="button" onClick={() => state.loadList(state.hasMore)} className="btn-ios-ghost btn-sm" disabled={state.listLoading}>重新加载</button>
            {state.hasMore && <button type="button" onClick={() => state.loadList()} className="btn-ios-ghost btn-sm" disabled={state.listLoading}>从最新加载</button>}
          </div>
        </div>}
        {state.hasMore && !state.listError && <button type="button" onClick={() => state.loadList(true)} disabled={state.listLoading}
          className="btn-ios-ghost w-full rounded-none py-3 text-sm">{state.listLoading && <Loader2 className="h-4 w-4 animate-spin" />}更多</button>}
      </div>}
      {state.detailOpen && <SiteMessageDialog labelledBy={heading} className="min-h-[min(20rem,85dvh)] max-w-2xl" returnFocusRef={trigger}>
          <div className="modal-header">
            <h2 id={heading} className="modal-title">站内信</h2>
            <button type="button" onClick={state.closeDetail} className="btn-ios-ghost btn-sm flex-shrink-0"><X className="h-4 w-4" />关闭</button>
          </div>
          <div className="modal-body relative" aria-busy={state.detailLoading}>
            {state.detailLoading && <div className="absolute inset-0 flex items-center justify-center bg-white/80 dark:bg-slate-800/80"><Loading text="加载站内信中..." /></div>}
            {state.detailError && <div role="alert" className="text-sm text-red-600 dark:text-red-400">{state.detailError}
              <button type="button" onClick={state.retryDetail} className="btn-ios-secondary mt-3">重新加载</button></div>}
            {state.detail && <>
              <h3 className="mb-4 whitespace-pre-wrap break-words text-base font-semibold text-slate-900 dark:text-slate-100">{state.detail.title ?? '标题缺失'}</h3>
              <p className="whitespace-pre-wrap break-words text-sm leading-7 text-slate-700 dark:text-slate-200">{state.detail.content ?? '正文缺失'}</p>
            </>}
            {state.readLoading && <p role="status" className="mt-3 text-xs text-slate-500 dark:text-slate-400">正在保存已读状态...</p>}
            {state.readError && <div role="alert" className="mt-3 text-sm text-red-600 dark:text-red-400">{state.readError}
              <button type="button" onClick={state.retryRead} disabled={state.readLoading} className="btn-ios-secondary mt-2">重试保存已读</button></div>}
          </div>
          <div className="modal-footer"><button type="button" onClick={state.closeDetail} className="btn-ios-secondary">关闭</button></div>
      </SiteMessageDialog>}
    </div>
  )
}
