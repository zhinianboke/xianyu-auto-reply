/** 记住当前网页的全量补单请求，刷新或丢失提交响应后继续使用同一编号。 */
import { createRequestId } from '@/utils/uuid'

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

export interface OrderFullSyncAttempt {
  key: string
  requestId: string
  recoverOnly: boolean
}

export function rememberOrderFullSyncAttempt(userId: number, accountId: string): OrderFullSyncAttempt {
  const key = `xianyu:order-full-sync:${userId}:${accountId}`
  let previous: string | null
  try {
    previous = window.sessionStorage.getItem(key)
  } catch {
    throw new Error('浏览器无法保存补单请求，请启用会话存储后重试')
  }
  if (previous !== null) {
    // 兼容先前版本保存的 UUID:毫秒时间格式；持久回执不按浏览器时钟过期。
    const [requestId, oldTimestamp] = previous.split(':')
    if (UUID_V4.test(requestId)) {
      return { key, requestId, recoverOnly: oldTimestamp !== undefined }
    }
    window.sessionStorage.removeItem(key)
    throw new Error('上次同步请求记录无效。如需重新补单，请再次点击。')
  }
  const requestId = createRequestId()
  try {
    window.sessionStorage.setItem(key, requestId)
  } catch {
    throw new Error('浏览器无法保存补单请求，请启用会话存储后重试')
  }
  return { key, requestId, recoverOnly: false }
}

/** 只清理已确认的请求；存储失败时保留结果并交由页面提示。 */
export function forgetOrderFullSyncAttempt({ key, requestId }: OrderFullSyncAttempt): boolean {
  try {
    const saved = window.sessionStorage.getItem(key)
    if (saved?.split(':', 1)[0] === requestId) window.sessionStorage.removeItem(key)
    return true
  } catch {
    return false
  }
}
