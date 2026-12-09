/** 代理设置，控制分销提货链接的可用状态。 */
import { Link2, Save } from 'lucide-react'
import { ButtonLoading, Loading } from '@/components/common/Loading'

interface AgentSettingsTabProps {
  enabled: boolean | undefined
  saving: boolean
  onChange: (enabled: boolean) => void
  onSave: () => void
}

export function AgentSettingsTab({ enabled, saving, onChange, onSave }: AgentSettingsTabProps) {
  const unavailable = typeof enabled !== 'boolean'
  const disabled = unavailable || saving

  return (
    <div className="vben-card relative">
      {saving && (
        <div role="status" className="absolute inset-0 z-10 flex items-center justify-center rounded-lg bg-white/80 dark:bg-slate-900/80">
          <Loading text="正在保存代理设置…" />
        </div>
      )}
      <div className="vben-card-header">
        <h2 className="vben-card-title"><Link2 className="h-4 w-4" />代理设置</h2>
      </div>
      <div className="vben-card-body space-y-4">
        <div className="flex items-center justify-between gap-4 py-3">
          <div>
            <label htmlFor="agent-pickup-enabled" className="font-medium text-slate-900 dark:text-slate-100">
              开启代理提货链接
            </label>
            <p id="agent-pickup-description" className="mt-1 text-sm text-slate-600 dark:text-slate-400">
              保存关闭后，已生成的代理提货链接也会暂停取卡。闲鱼订单发货照常运行。
            </p>
          </div>
          <label className="switch-ios shrink-0">
            <input
              id="agent-pickup-enabled"
              type="checkbox"
              role="switch"
              aria-describedby="agent-pickup-description"
              checked={enabled === true}
              disabled={disabled}
              onChange={(event) => onChange(event.target.checked)}
            />
            <span className="switch-slider" />
          </label>
        </div>
        {unavailable && (
          <p role="status" className="text-sm text-amber-700 dark:text-amber-300">未能读取代理提货设置，请刷新后重试。</p>
        )}
        <div className="flex justify-end pt-2">
          <button type="button" className="btn-ios-primary" disabled={disabled} onClick={onSave}>
            {saving ? <ButtonLoading /> : <Save className="h-4 w-4" />}保存代理设置
          </button>
        </div>
      </div>
    </div>
  )
}
