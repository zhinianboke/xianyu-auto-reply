/** 仪表盘模块共用的刷新按钮，加载期间防止重复提交。 */
import { RefreshCw } from 'lucide-react'

/** 接收按钮文案、当前模块的加载状态及刷新回调。 */
export function RefreshButton({ label, loading, onRefresh }: {
  label: string
  loading: boolean
  onRefresh: () => void
}) {
  return (
    <button
      type="button"
      className="btn-ios-secondary btn-sm shrink-0 whitespace-nowrap"
      disabled={loading}
      aria-busy={loading}
      onClick={onRefresh}
    >
      <RefreshCw className={`h-4 w-4 ${loading ? 'motion-safe:animate-spin' : ''}`} aria-hidden="true" />
      {label}
    </button>
  )
}
