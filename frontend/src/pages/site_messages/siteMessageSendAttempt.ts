/** 当前标签页的批量发送记录，只保存管理员范围、所选标识和请求 UUID。 */
import { createRequestId } from '@/utils/uuid'

const PREFIX = 'xianyu:site-message-dispatch:'
const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

interface SendAttempt { key: string; requestId: string }

/** 先保存请求标识再发送，关闭弹窗或刷新页面后仍可用原选择重试。 */
export function rememberSendAttempt(senderId: number, templateIds: string[], recipientIds: string[]): SendAttempt {
  const key = `${PREFIX}${senderId}:${JSON.stringify([templateIds, recipientIds])}`
  const previous = sessionStorage.getItem(key)
  if (previous !== null) {
    if (!UUID_V4.test(previous)) throw new Error('站内信发送记录格式异常')
    return { key, requestId: previous }
  }
  const requestId = createRequestId()
  sessionStorage.setItem(key, requestId)
  return { key, requestId }
}

/** 仅清除本次已确认的记录；同一选择之后可以发起新的发送。 */
export function forgetSendAttempt({ key, requestId }: SendAttempt): void {
  if (sessionStorage.getItem(key) === requestId) sessionStorage.removeItem(key)
}
