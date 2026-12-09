/** 当前聊天窗口的历史补偿：定时检查和页面恢复共用入口，避免依赖刷新。 */
import { useEffect, useRef } from 'react'

interface ChatSyncOptions {
  accountId: string
  enabled: boolean
  busy: boolean
  synchronize: (accountId: string) => Promise<void>
  onError: (error: Error) => void
}

/** 只补偿当前已订阅的账号；隐藏页面暂停，进行中的请求不会重叠执行。 */
export function useChatNewSync(options: ChatSyncOptions) {
  const optionsRef = useRef(options)
  const runningRef = useRef(false)
  useEffect(() => { optionsRef.current = options }, [options])

  useEffect(() => {
    let cancelled = false
    const synchronize = async () => {
      const current = optionsRef.current
      if (cancelled || document.visibilityState === 'hidden' || runningRef.current ||
        current.busy || !current.enabled || !current.accountId) return
      runningRef.current = true
      await Promise.resolve().then(() => current.synchronize(current.accountId))
        .catch((error: unknown) => {
          if (!cancelled) optionsRef.current.onError(
            error instanceof Error ? error : new Error(String(error || '聊天记录同步失败')),
          )
        })
        .finally(() => { runningRef.current = false })
    }
    const timer = window.setInterval(() => { void synchronize() }, 30000)
    const resume = () => { void synchronize() }
    document.addEventListener('visibilitychange', resume)
    return () => {
      cancelled = true
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', resume)
    }
  }, [])
}
