export const DEFAULT_AI_PRE_REPLY = {
  ai_pre_reply_enabled: false,
  ai_pre_reply_text: '收到，稍等一下',
  ai_pre_reply_cooldown_minutes: 30,
}

type AIPreReplySettings = typeof DEFAULT_AI_PRE_REPLY

interface AIPreReplyFieldsProps {
  value: AIPreReplySettings
  onChange: (value: AIPreReplySettings) => void
}

export function AIPreReplyFields({ value, onChange }: AIPreReplyFieldsProps) {
  return (
    <div className="space-y-3 rounded-xl border border-slate-100 bg-slate-50 p-3.5 dark:border-slate-800 dark:bg-slate-800/40">
      <div className="flex items-center justify-between gap-4">
        <div>
          <label id="ai-pre-reply-label" htmlFor="ai-pre-reply" className="text-sm font-medium text-slate-900 dark:text-slate-100">
            AI 生成前发送确认消息
          </label>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            调用模型前先给买家发一条消息。同一账号、买家和商品在冷却期间只发一次。
          </p>
        </div>
        <label className="switch-ios shrink-0">
          <input
            id="ai-pre-reply"
            type="checkbox"
            role="switch"
            aria-labelledby="ai-pre-reply-label"
            checked={value.ai_pre_reply_enabled}
            onChange={event => onChange({ ...value, ai_pre_reply_enabled: event.target.checked })}
          />
          <span className="switch-slider" />
        </label>
      </div>
      {value.ai_pre_reply_enabled && (
        <>
          <div className="input-group">
            <label className="input-label" htmlFor="ai-pre-reply-text">确认文案</label>
            <textarea
              id="ai-pre-reply-text"
              rows={2}
              maxLength={200}
              className="input-ios"
              value={value.ai_pre_reply_text}
              onChange={event => onChange({ ...value, ai_pre_reply_text: event.target.value })}
            />
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <label className="input-label mb-0" htmlFor="ai-pre-reply-cooldown">冷却时间</label>
            <input
              id="ai-pre-reply-cooldown"
              type="number"
              min={1}
              max={1440}
              className="input-ios w-28"
              value={value.ai_pre_reply_cooldown_minutes || ''}
              onChange={event => onChange({ ...value, ai_pre_reply_cooldown_minutes: Number(event.target.value) })}
            />
            <span className="text-sm text-slate-500 dark:text-slate-400">分钟（1–1440）</span>
          </div>
        </>
      )}
    </div>
  )
}
