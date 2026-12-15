/** Bark 聊天样式与标题设置；空模板使用默认动态标题。 */
import { defaultBarkChatTitleTemplate } from './notificationChannelConfig'

interface BarkChatSettingsProps {
  enabled: boolean
  titleTemplate: string
  onEnabledChange: (enabled: boolean) => void
  onTitleChange: (value: string) => void
}

export function BarkChatSettings({ enabled, titleTemplate, onEnabledChange, onTitleChange }: BarkChatSettingsProps) {
  return (
    <div className="space-y-2 border-t border-slate-200 pt-4 dark:border-slate-700">
      <label className="flex items-center gap-2 text-sm font-medium">
        <input type="checkbox" checked={enabled} onChange={(event) => onEnabledChange(event.target.checked)} />
        启用 Bark 聊天专用样式
      </label>
      {enabled && (
        <div>
          <label htmlFor="bark-chat-title-template" className="input-label">Bark 聊天标题模板</label>
          <input
            id="bark-chat-title-template"
            type="text"
            className="input-ios font-mono text-sm"
            value={titleTemplate}
            placeholder={defaultBarkChatTitleTemplate}
            onChange={(event) => onTitleChange(event.target.value)}
          />
          <p className="mt-1 break-words text-xs text-slate-500 dark:text-slate-400">
            留空使用「账号备注-买家昵称」。变量：{'{{account_remark}}'}、{'{{buyer_nick}}'}。无备注时使用账号 ID。
          </p>
        </div>
      )}
      <p className="text-xs text-slate-500 dark:text-slate-400">
        开启后按账号分组并使用聊天专用默认正文和图标；已有自定义正文和图标会保留。连接测试不使用聊天样式。
      </p>
    </div>
  )
}
