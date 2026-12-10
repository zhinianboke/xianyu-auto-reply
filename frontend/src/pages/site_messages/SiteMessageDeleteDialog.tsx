/** 站内信模板删除确认；只提交软删除操作，错误保留在当前弹窗。 */
import { useId, type RefObject } from 'react'
import { AlertTriangle, Loader2 } from 'lucide-react'
import { SiteMessageDialog } from '@/components/common/SiteMessageDialog'

interface Props {
  title: string
  deleting: boolean
  error: string
  trigger: RefObject<HTMLButtonElement>
  fallbackFocus: RefObject<HTMLElement>
  onConfirm: () => void
  onClose: () => void
}

/** 提示删除影响；默认聚焦关闭按钮，确认后交由页面提交。 */
export function SiteMessageDeleteDialog({ title, deleting, error, trigger, fallbackFocus, onConfirm, onClose }: Props) {
  const heading = useId()
  const description = useId()
  return (
    <SiteMessageDialog labelledBy={heading} describedBy={description} className="max-w-sm rounded-2xl"
      returnFocusRef={trigger} fallbackFocusRef={fallbackFocus}>
      <div className="modal-body space-y-3 text-center" aria-busy={deleting}>
        <span className="mx-auto flex h-10 w-10 items-center justify-center rounded-full bg-red-50 text-red-600 dark:bg-red-900/30 dark:text-red-400">
          <AlertTriangle className="h-5 w-5" aria-hidden="true" />
        </span>
        <h2 id={heading} className="modal-title">删除模板</h2>
        <p id={description} className="break-words text-sm text-slate-600 dark:text-slate-300">
          确定删除模板「{title}」吗？删除后不再显示，已发送的站内信不受影响。
        </p>
        {error && <p role="alert" className="break-words text-sm text-red-600 dark:text-red-400">{error}</p>}
      </div>
      <div className="modal-footer">
        <button type="button" className="btn-ios-secondary" onClick={onClose} disabled={deleting}>关闭</button>
        <button type="button" className="btn-ios-danger" onClick={onConfirm} disabled={deleting}>
          {deleting && <Loader2 className="h-4 w-4 animate-spin" />}{deleting ? '删除中…' : '删除'}
        </button>
      </div>
    </SiteMessageDialog>
  )
}
