import {
  runOnceGoofishCrawlJob,
  startGoofishCrawlJob,
  stopGoofishCrawlJob,
  type GoofishCrawlJob,
} from '@/api/goofishCrawler'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage } from '@/utils/apiError'

export function useGoofishCrawlActions(
  setLoading: (loading: boolean) => void,
  refreshJobs: () => Promise<void>,
  refreshOpenItems: (job: GoofishCrawlJob) => Promise<void>,
) {
  const addToast = useUIStore((state) => state.addToast)

  const perform = async (action: () => Promise<void>, failure: string) => {
    setLoading(true)
    try {
      await action()
      await refreshJobs()
    } catch (error) {
      addToast({ type: 'error', message: getApiErrorMessage(error, failure) })
    } finally {
      setLoading(false)
    }
  }

  const runOnce = (job: GoofishCrawlJob) => perform(async () => {
    addToast({ type: 'info', message: '开始执行一次采集，请稍候…', duration: 2500 })
    const result = await runOnceGoofishCrawlJob(job.id)
    if (result.success) {
      addToast({ type: 'success', message: `执行完成：写入 ${result.upserted} 条（抓到 ${result.total} 条）` })
      await refreshOpenItems(job)
    } else {
      addToast({ type: 'error', message: result.error || result.message || '执行失败' })
    }
  }, '执行失败')

  const start = (job: GoofishCrawlJob) => perform(async () => {
    const result = await startGoofishCrawlJob(job.id)
    addToast({ type: 'success', message: result.message || '已启动' })
  }, '启动失败')

  const stop = (job: GoofishCrawlJob) => perform(async () => {
    const result = await stopGoofishCrawlJob(job.id)
    addToast({ type: 'success', message: result.message || '已停止' })
  }, '停止失败')

  return { runOnce, start, stop }
}

export function secondsToText(seconds: number) {
  if (!Number.isFinite(seconds) || seconds <= 0) return '-'
  if (seconds < 60) return `${seconds}s`
  if (seconds % 60 === 0) return `${seconds / 60}min`
  return `${Math.floor(seconds / 60)}min ${seconds % 60}s`
}

