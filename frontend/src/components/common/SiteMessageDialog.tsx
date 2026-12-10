/** 站内信共用原生弹窗：隔离背景、仅按钮关闭并恢复触发位置。 */
import { useLayoutEffect, useRef, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { cn } from '@/utils/cn'

interface Props {
  labelledBy: string
  describedBy?: string
  className?: string
  initialFocusRef?: RefObject<HTMLElement>
  returnFocusRef?: RefObject<HTMLElement>
  fallbackFocusRef?: RefObject<HTMLElement>
  children: ReactNode
}

/** 只在挂载期间打开弹窗；若原触发控件已被移除或禁用，聚焦页面的稳定位置。 */
export function SiteMessageDialog({ labelledBy, describedBy, className, initialFocusRef, returnFocusRef, fallbackFocusRef, children }: Props) {
  const dialogRef = useRef<HTMLDialogElement>(null)

  useLayoutEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    const previous = document.activeElement
    const opener = returnFocusRef?.current ?? (previous instanceof HTMLElement ? previous : null)
    dialog.showModal()
    initialFocusRef?.current?.focus({ preventScroll: true })
    return () => {
      dialog.close()
      if (opener?.isConnected) opener.focus({ preventScroll: true })
      if (document.activeElement === document.body || dialog.contains(document.activeElement)) {
        fallbackFocusRef?.current?.focus({ preventScroll: true })
      }
    }
  }, [initialFocusRef, returnFocusRef, fallbackFocusRef])

  return createPortal(
    <dialog ref={dialogRef} aria-labelledby={labelledBy} aria-describedby={describedBy}
      onCancel={(event) => event.preventDefault()}
      className={cn('modal-content fixed inset-0 m-auto hidden min-h-0 w-[calc(100%-2rem)] p-0 text-slate-900 backdrop:bg-black/50 open:flex dark:text-slate-100 dark:backdrop:bg-black/70', className)}>
      {children}
    </dialog>, document.body,
  )
}
