import { useMemo, useRef, useState } from 'react'
import { Loader2, X } from 'lucide-react'
import { rechargeUser } from '@/api/admin'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage } from '@/utils/request'
import { formatBalanceAmount, parseBalanceAmount } from '@/utils/balanceAmount'
import type { User } from '@/types'

interface Props {
  user: User
  onClose: () => void
  onSuccess: () => void
}

/**
 * 管理员余额调整弹窗
 *
 * 金额支持正负：正数为充值，负数为扣减。展示当前余额与调整后预估余额
 * （预估值按 当前余额 + 输入金额 实时计算，仅供参考，最终以后端返回为准）。
 */
export function UserRechargeModal({ user, onClose, onSuccess }: Props) {
  const { addToast } = useUIStore()
  const [amount, setAmount] = useState('')
  const [remark, setRemark] = useState('')
  const [saving, setSaving] = useState(false)
  const submittingRef = useRef(false)

  const currentBalance = useMemo(() => {
    return parseBalanceAmount(user.balance ?? '0')
  }, [user.balance])

  const parsedAmount = useMemo(() => {
    return parseBalanceAmount(amount)
  }, [amount])

  const estimatedBalance = useMemo(() => {
    if (parsedAmount === null || currentBalance === null) return null
    return currentBalance + parsedAmount
  }, [currentBalance, parsedAmount])

  const handleSave = async () => {
    if (submittingRef.current) return
    const trimmed = amount.trim()
    if (trimmed === '' || trimmed === '-') {
      addToast({ type: 'warning', message: '请输入调整金额' })
      return
    }
    if (parsedAmount === null) {
      addToast({ type: 'warning', message: '请输入正确的金额，最多保留两位小数' })
      return
    }
    if (parsedAmount === 0n) {
      addToast({ type: 'warning', message: '调整金额不能为0' })
      return
    }
    if (estimatedBalance !== null && estimatedBalance < 0n && currentBalance !== null) {
      addToast({ type: 'warning', message: `当前余额 ¥${formatBalanceAmount(currentBalance)}，扣减后将为负，操作被拒绝` })
      return
    }

    // 同步占用提交锁，防止 React 更新禁用状态前重复发送资金调整请求。
    submittingRef.current = true
    setSaving(true)
    try {
      const result = await rechargeUser(user.user_id, { amount: trimmed, remark: remark.trim() })
      if (!result.success) {
        addToast({ type: 'error', message: result.message || '余额调整失败' })
        return
      }
      addToast({ type: 'success', message: result.message || '余额调整成功' })
      onSuccess()
    } catch (error) {
      addToast({ type: 'error', message: getApiErrorMessage(error, '余额调整失败') })
    } finally {
      submittingRef.current = false
      setSaving(false)
    }
  }

  return (
    <div className="modal-overlay">
      <div className="modal-content max-w-md">
        <div className="modal-header">
          <h2 className="modal-title">余额调整</h2>
          <button className="modal-close" onClick={onClose} disabled={saving}>
            <X className="w-5 h-5" />
          </button>
        </div>
        <div className="modal-body">
          <div className="space-y-4">
            <div className="input-group">
              <label className="input-label">目标用户</label>
              <input className="input-ios" value={user.username} disabled readOnly />
            </div>
            <div className="flex items-center justify-between rounded-lg bg-slate-50 dark:bg-slate-700/40 px-4 py-3">
              <span className="text-sm text-slate-500 dark:text-slate-400">当前余额</span>
              <span className="font-medium text-slate-700 dark:text-slate-200 tabular-nums">{currentBalance === null ? '余额数据异常' : `¥${formatBalanceAmount(currentBalance)}`}</span>
            </div>
            <div className="input-group">
              <label className="input-label">调整金额 <span className="text-red-500">*</span></label>
              <input
                className="input-ios"
                type="text"
                inputMode="decimal"
                value={amount}
                disabled={saving}
                onChange={(event) => setAmount(event.target.value)}
                placeholder="正数为充值，负数为扣减，如 10.00 或 -5.00"
              />
            </div>
            <div className="flex items-center justify-between rounded-lg bg-blue-50 dark:bg-blue-900/20 px-4 py-3">
              <span className="text-sm text-slate-500 dark:text-slate-400">调整后余额（预估）</span>
              <span className={`font-medium tabular-nums ${estimatedBalance !== null && estimatedBalance < 0n ? 'text-red-500' : 'text-blue-600 dark:text-blue-400'}`}>
                {estimatedBalance === null ? '—' : `¥${formatBalanceAmount(estimatedBalance)}`}
              </span>
            </div>
            <div className="input-group">
              <label className="input-label">备注</label>
              <input
                className="input-ios"
                value={remark}
                disabled={saving}
                onChange={(event) => setRemark(event.target.value)}
                placeholder="可选，记录本次调整原因"
                maxLength={200}
              />
            </div>
          </div>
        </div>
        <div className="modal-footer">
          <button className="btn-ios-secondary" onClick={onClose} disabled={saving}>取消</button>
          <button className="btn-ios-primary" onClick={handleSave} disabled={saving}>
            {saving && <Loader2 className="w-4 h-4 animate-spin" />}
            确定
          </button>
        </div>
      </div>
    </div>
  )
}

export default UserRechargeModal
