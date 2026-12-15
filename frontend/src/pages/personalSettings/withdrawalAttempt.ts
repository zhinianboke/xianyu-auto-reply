/** 仅在当前标签页保留未确认结果的提现，刷新后仍可按原编号核对。 */
import type { WithdrawPreview } from '@/api/payment'

export type WithdrawalAttempt = WithdrawPreview & { requestId: string }

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
const storageKey = (userId: number) => `xianyu:withdrawal:${userId}`

/** 读取指定用户的待确认请求，异常数据不以新请求覆盖。 */
export function readWithdrawalAttempt(userId: number): WithdrawalAttempt | null {
  const raw = sessionStorage.getItem(storageKey(userId))
  if (raw === null) return null
  let value: Partial<WithdrawalAttempt> | null
  try {
    value = JSON.parse(raw) as Partial<WithdrawalAttempt> | null
  } catch {
    throw new Error('上次提现请求记录无效，请先核对结算记录')
  }
  if (!value || typeof value.requestId !== 'string' || !UUID_V4.test(value.requestId)
    || ![value.amount, value.fee_rate, value.actual_amount, value.fee_amount].every(item => typeof item === 'string')) {
    throw new Error('上次提现请求记录无效，请先核对结算记录')
  }
  return value as WithdrawalAttempt
}

/** 发送前保存确认数据；已有未确认结果时不得以新请求覆盖。 */
export function saveWithdrawalAttempt(userId: number, attempt: WithdrawalAttempt): void {
  const previous = readWithdrawalAttempt(userId)
  if (previous && previous.requestId !== attempt.requestId) throw new Error('请先确认上一笔提现结果')
  if (!previous) sessionStorage.setItem(storageKey(userId), JSON.stringify(attempt))
}

/** 只在收到明确结果后移除原编号。 */
export function clearWithdrawalAttempt(userId: number, requestId: string): void {
  if (readWithdrawalAttempt(userId)?.requestId === requestId) sessionStorage.removeItem(storageKey(userId))
}
