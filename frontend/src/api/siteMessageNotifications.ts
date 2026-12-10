/** 当前用户站内信API：10条游标读取、详情和独立已读确认，响应异常明确报错。 */
import { get, put } from '@/utils/request'
import { isApiResponse } from '@/utils/apiResponse'
import type { ApiResponse } from '@/types'

export interface SiteMessageNotice {
  id: string
  title: string | null
  is_read: boolean
  created_at: string | null
}

export interface SiteMessageDetail extends SiteMessageNotice { content: string | null }
export interface SiteMessageNoticePage {
  items: SiteMessageNotice[]
  has_more: boolean
  next_cursor: string | null
}

const PREFIX = '/api/v1/site-message-notifications'
const isRecord = (value: unknown): value is Record<string, unknown> =>
  Boolean(value && typeof value === 'object' && !Array.isArray(value))
const isText = (value: unknown) => value === null || typeof value === 'string'
const isNotice = (value: unknown): value is SiteMessageNotice => isRecord(value)
  && typeof value.id === 'string' && value.id.length > 0 && isText(value.title)
  && typeof value.is_read === 'boolean' && isText(value.created_at)

/** 复用统一响应校验；业务失败保留后端message，损坏的成功响应禁止当作空结果。 */
function check<T>(response: ApiResponse<T>, valid: (value: unknown) => boolean): ApiResponse<T> {
  if (!isApiResponse(response) || (response.success && !valid(response.data))) {
    throw new Error('站内信响应不完整或格式异常，请重新加载')
  }
  return response
}

/** 获取个人未读数量；接收用户始终由后端认证确定。 */
export function getUnreadSiteMessages(signal: AbortSignal) {
  return get<ApiResponse<{ unread_count: number }>>(`${PREFIX}/unread`, { signal })
    .then((response) => check(response, (data) => isRecord(data)
      && Number.isSafeInteger(data.unread_count) && Number(data.unread_count) >= 0))
}

/** 获取10个标题；before为空从最新开始，游标为上一批最后一条真实通知。 */
export function getSiteMessageNotices(before: string | null, signal: AbortSignal) {
  return get<ApiResponse<SiteMessageNoticePage>>(PREFIX, { params: before ? { before } : {}, signal })
    .then((response) => check(response, (data) => isRecord(data) && Array.isArray(data.items)
      && data.items.length <= 10 && data.items.every(isNotice) && typeof data.has_more === 'boolean'
      && (data.has_more ? typeof data.next_cursor === 'string' && data.items.length === 10
        && data.next_cursor === data.items[9].id : data.next_cursor === null)))
}

/** 只读获取标题正文，加载失败不触发已读写入。 */
export function getSiteMessageDetail(id: string, signal: AbortSignal) {
  return get<ApiResponse<SiteMessageDetail>>(`${PREFIX}/${encodeURIComponent(id)}`, { signal })
    .then((response) => check(response, (data) => isNotice(data)
      && data.id === id && isText((data as unknown as Record<string, unknown>).content)))
}

/** 详情已展示后幂等确认已读；失败保留未读并允许用户显式重试。 */
export function markSiteMessageRead(id: string, signal?: AbortSignal) {
  return put<ApiResponse<{ id: string; is_read: boolean }>>(`${PREFIX}/${encodeURIComponent(id)}/read`, undefined, { signal })
    .then((response) => check(response, (data) => isRecord(data) && data.id === id && data.is_read === true))
}
