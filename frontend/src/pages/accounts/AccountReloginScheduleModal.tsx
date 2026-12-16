import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Loader2, X } from 'lucide-react'
import {
  getAccountReloginSchedule,
  MAX_RELOGIN_INTERVAL_HOURS,
  updateAccountReloginSchedule,
  type AccountReloginSchedule,
} from '@/api/accounts'
import { useUIStore } from '@/store/uiStore'
import { formatBeijingDateTime, normalizeMinuteTime } from '@/utils/date'
import { getApiErrorMessage } from '@/utils/request'

interface Props {
  accountId: string
  onClose: () => void
  onViewProgress: (sessionId: string) => void
}

export function AccountReloginScheduleModal({ accountId, onClose, onViewProgress }: Props) {
  const { addToast } = useUIStore()
  const [schedule, setSchedule] = useState<AccountReloginSchedule | null>(null)
  const [enabled, setEnabled] = useState(false)
  const [mode, setMode] = useState<'interval' | 'daily'>('interval')
  const [interval, setInterval] = useState('')
  const [dailyTime, setDailyTime] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    getAccountReloginSchedule(accountId)
      .then(result => {
        if (!active) return
        setSchedule(result)
        setEnabled(result.enabled)
        setMode(result.daily_time ? 'daily' : 'interval')
        setInterval(String(result.interval_hours))
        setDailyTime(result.daily_time ?? '')
      })
      .catch(error => {
        if (active) setError(getApiErrorMessage(error, '加载自动重登设置失败'))
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => { active = false }
  }, [accountId])

  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!schedule || saving) return

    const intervalHours = mode === 'interval' ? Number(interval) : schedule.interval_hours
    if (mode === 'interval' && (!Number.isInteger(intervalHours) || intervalHours < 1 || intervalHours > MAX_RELOGIN_INTERVAL_HOURS)) {
      setError(`请输入 1 至 ${MAX_RELOGIN_INTERVAL_HOURS} 小时的整数`)
      return
    }
    const executionTime = mode === 'daily' ? normalizeMinuteTime(dailyTime) : null
    if (mode === 'daily' && !executionTime) {
      setError('请输入有效的每日执行时间')
      return
    }

    setError('')
    setSaving(true)
    try {
      const result = await updateAccountReloginSchedule(accountId, {
        enabled,
        interval_hours: intervalHours,
        daily_time: executionTime,
      })
      setSchedule(result)
      setEnabled(result.enabled)
      setMode(result.daily_time ? 'daily' : 'interval')
      setInterval(String(result.interval_hours))
      setDailyTime(result.daily_time ?? '')
      addToast({ type: 'success', message: '自动重登设置已保存' })
    } catch (error) {
      setError(getApiErrorMessage(error, '保存自动重登设置失败'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="modal-overlay">
      <div className="modal-content max-w-sm" role="dialog" aria-modal="true" aria-labelledby="relogin-schedule-title">
        <div className="modal-header">
          <h2 id="relogin-schedule-title" className="modal-title">自动重登</h2>
          <button type="button" onClick={onClose} className="modal-close" aria-label="关闭" disabled={saving}>
            <X className="w-4 h-4" />
          </button>
        </div>
        <form onSubmit={save}>
          <div className="modal-body space-y-4">
            <p className="break-all text-sm text-slate-600 dark:text-slate-300">账号 {accountId}</p>
            {loading && (
              <p className="flex items-center gap-2 text-sm text-slate-500 dark:text-slate-400" role="status">
                <Loader2 className="w-4 h-4 animate-spin" /> 正在加载设置
              </p>
            )}
            {schedule && (
              <>
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={enabled} onChange={event => setEnabled(event.target.checked)} disabled={saving} />
                  开启自动重登
                </label>
                <fieldset disabled={saving}>
                  <legend className="input-label">重登方式</legend>
                  <div className="flex flex-wrap gap-x-4 gap-y-2">
                    <label className="flex items-center gap-2 text-sm">
                      <input type="radio" name="relogin-mode" checked={mode === 'interval'} onChange={() => setMode('interval')} />
                      按间隔
                    </label>
                    <label className="flex items-center gap-2 text-sm">
                      <input type="radio" name="relogin-mode" checked={mode === 'daily'} onChange={() => setMode('daily')} />
                      每天固定时间
                    </label>
                  </div>
                </fieldset>
                {mode === 'interval' ? (
                  <div className="input-group">
                    <label htmlFor="relogin-interval" className="input-label">重登间隔（小时）</label>
                    <input
                      id="relogin-interval"
                      type="number"
                      min={1}
                      max={MAX_RELOGIN_INTERVAL_HOURS}
                      step={1}
                      required
                      value={interval}
                      onChange={event => setInterval(event.target.value)}
                      disabled={saving}
                      className="input-ios"
                    />
                  </div>
                ) : (
                  <div className="input-group">
                    <label htmlFor="relogin-daily-time" className="input-label">每日执行时间（北京时间）</label>
                    <input
                      id="relogin-daily-time"
                      type="time"
                      step={60}
                      required
                      value={dailyTime}
                      onChange={event => setDailyTime(event.target.value)}
                      disabled={saving}
                      className="input-ios"
                    />
                  </div>
                )}
                <dl className="space-y-2 rounded-lg bg-slate-50 px-3 py-2 text-sm dark:bg-slate-700/40">
                  <div>
                    <dt className="text-xs text-slate-500 dark:text-slate-400">下次执行时间（北京时间）</dt>
                    <dd>{formatBeijingDateTime(schedule.next_due_at)}</dd>
                  </div>
                  <div>
                    <dt className="text-xs text-slate-500 dark:text-slate-400">上次结果</dt>
                    <dd className="break-words">{schedule.last_result || '暂无记录'}</dd>
                  </div>
                </dl>
                {schedule.paused_reason && (
                  <p className="break-words rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800 dark:bg-amber-900/30 dark:text-amber-300">
                    已暂停。{schedule.paused_reason}
                  </p>
                )}
                {schedule.session_id && (
                  <button
                    type="button"
                    className="btn-ios-secondary btn-sm"
                    disabled={saving}
                    onClick={() => {
                      if (schedule.session_id) onViewProgress(schedule.session_id)
                    }}
                  >
                    查看登录进度
                  </button>
                )}
              </>
            )}
            {error && <p className="break-words text-sm text-red-600 dark:text-red-400" role="alert">{error}</p>}
          </div>
          <div className="modal-footer">
            <button type="button" onClick={onClose} className="btn-ios-secondary" disabled={saving}>关闭</button>
            <button type="submit" className="btn-ios-primary" disabled={!schedule || saving}>
              {saving ? '保存中…' : schedule?.paused_reason && enabled ? '保存并恢复' : '保存'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
