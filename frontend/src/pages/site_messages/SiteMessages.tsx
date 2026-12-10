/** 管理员站内信页面：模板管理及向所选用户批量发送。 */
import { useEffect, useRef, useState } from 'react'
import { Mail, Plus, RefreshCw, Send } from 'lucide-react'
import { Loading } from '@/components/common/Loading'
import { Pager } from '@/components/common/Pager'
import { useAuthStore } from '@/store/authStore'
import { formatBeijingDateTime } from '@/utils/date'
import { SiteMessageTemplateModal } from './SiteMessageTemplateModal'
import { SiteMessageSendModal } from './SiteMessageSendModal'
import { SiteMessageDeleteDialog } from './SiteMessageDeleteDialog'
import { useSiteMessageTemplates } from './useSiteMessageTemplates'

/** 展示系统共享模板；正文通过普通文本节点转义，不显示主键。 */
export function SiteMessages() {
  const { user } = useAuthStore()
  const state = useSiteMessageTemplates()
  const [sender, setSender] = useState<number | undefined>(undefined)
  const pageHeading = useRef<HTMLHeadingElement>(null)
  const sendTrigger = useRef<HTMLButtonElement>(null)
  const editorTrigger = useRef<HTMLButtonElement | null>(null)
  const deleteTrigger = useRef<HTMLButtonElement | null>(null)
  useEffect(() => setSender(undefined), [user?.user_id, user?.is_admin])
  const busy = state.loading || state.saving || state.deleting
  if (!user?.is_admin) return <div className="vben-card p-6">仅管理员可管理站内信模板</div>

  return (
    <div className="flex h-[calc(100dvh-140px)] min-h-0 flex-col gap-4 sm:h-[calc(100dvh-148px)] lg:h-[calc(100dvh-164px)]">
      <div className="flex flex-shrink-0 flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 ref={pageHeading} tabIndex={-1} className="page-title">站内信</h1>
          <p className="page-description">管理站内信模板并发送给指定用户，正文最多2000字</p>
        </div>
        <div className="flex flex-wrap gap-3">
          <button ref={sendTrigger} type="button" onClick={() => setSender(user.user_id)} disabled={busy} className="btn-ios-primary">
            <Send className="h-4 w-4" />发送站内信
          </button>
          <button type="button" onClick={(event) => { editorTrigger.current = event.currentTarget; state.openEditor(null) }} disabled={busy} className="btn-ios-primary">
            <Plus className="h-4 w-4" />新建模板
          </button>
          <button type="button" onClick={state.reload} disabled={busy} className="btn-ios-secondary">
            <RefreshCw className={`h-4 w-4 ${state.loading ? 'animate-spin' : ''}`} />刷新
          </button>
        </div>
      </div>
      <section className="vben-card flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <div className="vben-card-header"><h2 className="vben-card-title"><Mail className="h-4 w-4" />模板列表</h2></div>
        {state.error && <div role="alert" className="px-4 py-3 text-sm text-red-600 dark:text-red-400">{state.error}，请点击刷新重试</div>}
        <div className="relative flex min-h-0 flex-1 flex-col" aria-busy={state.loading}>
          <div className="table-scroll">
            <table className="table-ios w-full min-w-[680px] text-left text-sm">
              <thead className="bg-slate-50 text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                <tr><th className="px-4 py-3">标题</th><th className="px-4 py-3">正文</th><th className="px-4 py-3">创建时间</th><th className="px-4 py-3">更新时间</th><th className="px-4 py-3">操作</th></tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-slate-700">
                {!state.error && state.items.map((item) => (
                  <tr key={item.id} className="text-slate-700 transition-colors hover:bg-slate-50 dark:text-slate-200 dark:hover:bg-slate-700/30">
                    <td className="max-w-[220px] break-words px-4 py-3">{item.title}</td>
                    <td className="max-w-[320px] px-4 py-3"><p className="line-clamp-3 whitespace-pre-wrap break-words">{item.content}</p></td>
                    <td className="whitespace-nowrap px-4 py-3">{formatBeijingDateTime(item.created_at)}</td>
                    <td className="whitespace-nowrap px-4 py-3">{formatBeijingDateTime(item.updated_at)}</td>
                    <td className="whitespace-nowrap px-4 py-3">
                      <button type="button" onClick={(event) => { editorTrigger.current = event.currentTarget; state.openEditor(item) }} disabled={busy} className="btn-ios-ghost btn-sm">修改</button>
                      <button type="button" onClick={(event) => { deleteTrigger.current = event.currentTarget; state.openDelete(item) }} disabled={busy} className="btn-ios-ghost btn-sm text-red-500">删除</button>
                    </td>
                  </tr>
                ))}
                {!state.loading && !state.error && state.items.length === 0 && (
                  <tr><td colSpan={5} className="py-16 text-center text-slate-500 dark:text-slate-400">
                    <Mail className="mx-auto mb-3 h-12 w-12 text-slate-300 dark:text-slate-600" />暂无模板，点击「新建模板」添加
                  </td></tr>
                )}
              </tbody>
            </table>
          </div>
          {state.loading && <div className="absolute inset-0 z-10 flex items-center justify-center bg-white/80 dark:bg-slate-900/80"><Loading text="加载模板中..." /></div>}
        </div>
        <Pager page={state.page} pageSize={state.pageSize} total={state.total} loading={busy}
          onPageChange={state.setPage} onPageSizeChange={state.setPageSize} />
      </section>
      {state.modalOpen && <SiteMessageTemplateModal item={state.editing} saving={state.saving} error={state.mutationError}
        trigger={editorTrigger} fallbackFocus={pageHeading} onSave={state.save} onClose={state.closeEditor} />}
      {sender !== undefined && sender === user.user_id && <SiteMessageSendModal key={sender} senderId={sender}
        trigger={sendTrigger} fallbackFocus={pageHeading} onClose={() => setSender(undefined)} />}
      {state.deletingItem && <SiteMessageDeleteDialog title={state.deletingItem.title ?? '标题缺失'} deleting={state.deleting} error={state.mutationError}
        trigger={deleteTrigger} fallbackFocus={pageHeading} onConfirm={state.remove} onClose={state.closeDelete} />}
    </div>
  )
}
