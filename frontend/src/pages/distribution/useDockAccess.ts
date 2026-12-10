/** 货源广场两个标签共用的对接校验与加载状态。 */
import { useEffect, useRef, useState } from 'react'
import { checkDockAccess, type DockAccessTarget } from '@/api/distribution'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage } from '@/utils/apiError'

export function useDockAccess() {
  const addToast = useUIStore(state => state.addToast)
  const [checking, setChecking] = useState<DockAccessTarget | null>(null)
  const pending = useRef<AbortController | null>(null)

  useEffect(() => () => pending.current?.abort(), [])

  function openIfAllowed(target: DockAccessTarget, onAllowed: () => void) {
    if (pending.current) return
    const controller = new AbortController()
    pending.current = controller
    setChecking(target)

    void checkDockAccess(target, controller.signal).then(result => {
      if (controller.signal.aborted) return
      if (result.success) {
        onAllowed()
      } else {
        addToast({ type: 'error', message: result.message || '货源对接校验失败' })
      }
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) {
        addToast({ type: 'error', message: getApiErrorMessage(error, '货源对接校验失败，请稍后重试') })
      }
    }).finally(() => {
      pending.current = null
      if (!controller.signal.aborted) setChecking(null)
    })
  }

  return { checking, openIfAllowed }
}
