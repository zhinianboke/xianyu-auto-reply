/** 代理设置，控制分销提货链接的可用状态。 */
import { Link2, Save } from 'lucide-react'
import { ButtonLoading, Loading } from '@/components/common/Loading'

interface AgentSettingsTabProps {
  pickupEnabled: boolean | undefined
  distributionEnabled: boolean | undefined
  saving: boolean
  onChangePickup: (enabled: boolean) => void
  onChangeDistribution: (enabled: boolean) => void
  onSave: () => void
}

export function AgentSettingsTab({ pickupEnabled, distributionEnabled, saving, onChangePickup, onChangeDistribution, onSave }: AgentSettingsTabProps) {
  const unavailable = typeof pickupEnabled !== 'boolean' || typeof distributionEnabled !== 'boolean'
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
              此开关控制提货链接；「允许分销」总开关关闭时，提货链接和代销订单发货都会暂停。
            </p>
          </div>
          <label className="switch-ios shrink-0">
            <input
              id="agent-pickup-enabled"
              type="checkbox"
              role="switch"
              aria-describedby="agent-pickup-description"
              checked={pickupEnabled === true}
              disabled={disabled}
              onChange={(event) => onChangePickup(event.target.checked)}
            />
            <span className="switch-slider" />
          </label>
        </div>
        <div className="flex items-center justify-between gap-4 border-t border-slate-200 py-3 dark:border-slate-700">
          <div>
            <label htmlFor="distribution-enabled" className="font-medium text-slate-900 dark:text-slate-100">允许分销</label>
            <p id="distribution-enabled-description" className="mt-1 text-sm text-slate-600 dark:text-slate-400">
              关闭后将禁止新建可对接卡券、代销提货及闲鱼代销订单发货，并锁定分销管理下的全部功能。
            </p>
          </div>
          <label className="switch-ios shrink-0">
            <input
              id="distribution-enabled"
              type="checkbox"
              role="switch"
              aria-describedby="distribution-enabled-description"
              checked={distributionEnabled === true}
              disabled={disabled}
              onChange={(event) => onChangeDistribution(event.target.checked)}
            />
            <span className="switch-slider" />
          </label>
        </div>
        {unavailable && (
          <p role="status" className="text-sm text-amber-700 dark:text-amber-300">未能读取代理或分销设置，请刷新后重试。</p>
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
