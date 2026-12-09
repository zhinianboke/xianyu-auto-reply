/** 管理端扫码状态轮询：串行请求，切换或卸载时取消旧请求，旧结果不能影响当前会话。 */
import { useCallback, useEffect, useRef } from 'react'
import { getSharedSessionStatus, type SharedScanWorker } from '@/api/sharedScan'
import { getApiErrorMessage } from '@/utils/apiError'

const POLL_INTERVAL = 3000

/** 接收真实状态和用户可见错误回调，返回启动、停止轮询的方法。 */
export function useSharedScanPolling(
  onWorkers: (workers: SharedScanWorker[]) => void,
  onError: (message: string) => void,
) {
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const request = useRef<AbortController | null>(null)
  const mounted = useRef(true)
  const callbacks = useRef({ onWorkers, onError })
  callbacks.current = { onWorkers, onError }

  const stopPolling = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = null
    request.current?.abort()
    request.current = null
  }, [])

  const startPolling = useCallback((sessionId: string) => {
    stopPolling()
    if (!mounted.current) return
    const controller = new AbortController()
    request.current = controller
    const isCurrent = () => !controller.signal.aborted && request.current === controller
    const poll = async () => {
      try {
        const result = await getSharedSessionStatus(sessionId, controller.signal)
        if (!isCurrent()) return
        if (!result.success || !result.data) {
          stopPolling()
          callbacks.current.onError(result.message || '获取兼职扫码状态失败')
          return
        }
        callbacks.current.onWorkers(result.data.part_time_workers)
        if (isCurrent()) timer.current = setTimeout(() => void poll(), POLL_INTERVAL)
      } catch (reason) {
        if (!isCurrent()) return
        stopPolling()
        callbacks.current.onError(getApiErrorMessage(reason, '获取兼职扫码状态失败'))
      }
    }
    void poll()
  }, [stopPolling])

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      stopPolling()
    }
  }, [stopPolling])
  return { startPolling, stopPolling }
}
