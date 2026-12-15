import { useEffect, useRef, useState } from 'react'
import { isAxiosError } from 'axios'
import { getOrderFullSync, startOrderFullSync, type OrderFullSyncProgress } from '@/api/orders'
import { useAuthStore } from '@/store/authStore'
import { useUIStore } from '@/store/uiStore'
import { ApiBusinessError, getApiErrorMessage } from '@/utils/apiError'
import {
  forgetOrderFullSyncAttempt,
  rememberOrderFullSyncAttempt,
  type OrderFullSyncAttempt,
} from './orderFullSyncAttempt'

const POLL_INTERVAL = 2000
const POLL_RETRY_DELAYS = [2000, 4000, 8000]

/** 等待下一次查询；离开订单页后停止轮询，不取消已提交的后台同步。 */
function waitForNextPoll(signal: AbortSignal, delay = POLL_INTERVAL): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve()
      return
    }
    const timer = window.setTimeout(finish, delay)
    function finish() {
      window.clearTimeout(timer)
      signal.removeEventListener('abort', finish)
      resolve()
    }
    signal.addEventListener('abort', finish, { once: true })
  })
}

/** 只重试进度查询的临时错误，不重试鉴权失败、任务已过期或提交操作。 */
function isRetryableProgressError(error: unknown): boolean {
  if (isAxiosError(error)) {
    if (error.response) return [429, 500, 502, 503, 504].includes(error.response.status)
    return ['ERR_NETWORK', 'ECONNABORTED', 'ETIMEDOUT'].includes(error.code || '')
  }
  return error instanceof ApiBusinessError && [429, 500, 502, 503, 504].includes(error.code ?? 0)
}

/** 查询同一个任务；临时错误按有限次数退避，取消后立即退出。 */
async function queryProgress(accountId: string, taskId: string, signal: AbortSignal, authRevision: number) {
  for (let retry = 0; !signal.aborted; retry++) {
    try {
      const response = await getOrderFullSync(accountId, taskId, signal, authRevision)
      if (!response.success || !response.data) throw new ApiBusinessError(response.message, response.code)
      return response.data
    } catch (error) {
      if (signal.aborted) return
      if (retry >= POLL_RETRY_DELAYS.length || !isRetryableProgressError(error)) throw error
      await waitForNextPoll(signal, POLL_RETRY_DELAYS[retry])
    }
  }
}

/** 提交网页全量补单并轮询状态，让结束提示与真实落库结果一致。 */
export function useOrderFullSync(onOrdersChanged: () => void) {
  const addToast = useUIStore((state) => state.addToast)
  const [syncing, setSyncing] = useState(false)
  const [progress, setProgress] = useState<OrderFullSyncProgress | null>(null)
  const active = useRef<AbortController | null>(null)
  const tracked = useRef(new Map<string, OrderFullSyncProgress>())
  const refresh = useRef(onOrdersChanged)
  refresh.current = onOrdersChanged

  useEffect(() => () => {
    const controller = active.current
    active.current = null
    controller?.abort()
  }, [])

  const start = async (accountId: string) => {
    if (active.current) return
    if (!accountId) {
      addToast({ type: 'warning', message: '请先选择账号' })
      return
    }
    const session = useAuthStore.getState()
    const userId = session.user?.user_id
    if (!userId || !session.isAuthenticated || session.isLoggingOut) {
      addToast({ type: 'error', message: '登录状态已失效，请重新登录' })
      return
    }
    const controller = new AbortController()
    active.current = controller
    // 仅终止本页轮询，保留原账号回执；后端同步继续独立执行。
    const unsubscribe = useAuthStore.subscribe((current) => {
      if (current.authRevision !== session.authRevision || current.user?.user_id !== userId
          || !current.isAuthenticated || current.isLoggingOut) {
        tracked.current.clear()
        controller.abort()
      }
    })
    setSyncing(true)
    setProgress(null)
    let attempt: OrderFullSyncAttempt | undefined
    try {
      attempt = rememberOrderFullSyncAttempt(userId, accountId)
      let status = tracked.current.get(attempt.requestId)
      if (!status) {
        const submitted = await startOrderFullSync(
          accountId, attempt.requestId, attempt.recoverOnly, controller.signal, session.authRevision,
        )
        if (controller.signal.aborted) return
        if (!submitted.success || !submitted.data) {
          throw new ApiBusinessError(submitted.message, submitted.code)
        }
        status = submitted.data
        tracked.current.set(attempt.requestId, status)
      }
      setProgress(status)
      while (status.state === 'queued' || status.state === 'running') {
        await waitForNextPoll(controller.signal)
        if (controller.signal.aborted) return
        const response = await queryProgress(accountId, status.task_id, controller.signal, session.authRevision)
        if (!response || controller.signal.aborted) return
        status = response
        tracked.current.set(attempt.requestId, status)
        setProgress(status)
      }
      const cleared = forgetOrderFullSyncAttempt(attempt)
      tracked.current.delete(attempt.requestId)
      const type = status.state === 'completed' ? 'success'
        : status.state === 'partial' || status.state === 'interrupted' ? 'warning' : 'error'
      addToast({ type, message: cleared ? status.message : `${status.message}。浏览器未能清除本次请求记录。` })
      if (status.state !== 'failed') refresh.current()
    } catch (error) {
      if (!controller.signal.aborted) {
        const code = error instanceof ApiBusinessError ? error.code : undefined
        const missing = code === 404 || code === 410
        if (attempt && missing) tracked.current.delete(attempt.requestId)
        const cleared = code !== 410 || !attempt || forgetOrderFullSyncAttempt(attempt)
        const reason = getApiErrorMessage(error, '订单同步请求失败')
        const message = cleared ? reason : `${reason}。浏览器未能清除本次请求记录。`
        const retryable = !!attempt && isRetryableProgressError(error)
        addToast({ type: retryable ? 'warning' : 'error', message: retryable
          ? `暂时无法确认同步状态，再次点击将继续查询原请求。${message}`
          : message })
      }
    } finally {
      unsubscribe()
      if (active.current === controller) {
        active.current = null
        setSyncing(false)
        setProgress(null)
      }
    }
  }

  return { start, syncing, progress }
}
