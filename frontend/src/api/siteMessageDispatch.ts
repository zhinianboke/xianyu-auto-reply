/** 管理员批量站内信：复用模板查询，分页查找接收用户，发送时仅提交所选标识。 */
import { get, post } from '@/utils/request'
import { isApiResponse } from '@/utils/apiResponse'
import type { ApiResponse } from '@/types'
import { getSiteMessageTemplates } from './siteMessageTemplates'

export interface SiteMessageSelectionPage<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

export interface SiteMessageRecipient {
  id: string
  username: string
  email: string | null
}

export interface SiteMessageDispatchRequest {
  request_id: string
  template_ids: string[]
  recipient_ids: string[]
}

interface SiteMessageDispatchResult {
  template_count: number
  recipient_count: number
  sent_count: number
}

export const MAX_SITE_MESSAGE_DELIVERIES = 10000
const PREFIX = '/api/v1/admin/site-message-notifications'
const isRecord = (value: unknown): value is Record<string, unknown> =>
  Boolean(value && typeof value === 'object' && !Array.isArray(value))
const isRecipient = (item: unknown): item is SiteMessageRecipient =>
  isRecord(item) && typeof item.id === 'string' && /^[1-9][0-9]{0,18}$/.test(item.id)
  && typeof item.username === 'string' && (item.email === null || typeof item.email === 'string')

/** 发送弹窗使用的模板分页，沿用管理员模板接口及响应校验。 */
export function findDispatchTemplates(page: number, pageSize: number, keyword: string) {
  return getSiteMessageTemplates(page, pageSize, undefined, keyword)
}

/** 分页选用户；字符串标识避免 JavaScript 丢失数据库整数精度。 */
export function findDispatchRecipients(page: number, pageSize: number, keyword: string) {
  return get<ApiResponse<SiteMessageSelectionPage<SiteMessageRecipient>>>(`${PREFIX}/recipients`, {
    params: { page, page_size: pageSize, keyword },
  }).then((response) => {
    const data = response?.data
    if (!isApiResponse(response) || (response.success && (!isRecord(data) || !Array.isArray(data.items)
      || !Number.isSafeInteger(data.total) || data.total < data.items.length || data.items.length > pageSize
      || data.page !== page || data.page_size !== pageSize || !data.items.every(isRecipient)))) {
      throw new Error('接收用户响应不完整，请重新查询')
    }
    return response
  })
}

/** 一次读取全部可接收用户；完整成功后才替换勾选，不因本页或关键字截断。 */
export function findAllDispatchRecipients(signal: AbortSignal) {
  return get<ApiResponse<{ items: SiteMessageRecipient[]; total: number }>>(`${PREFIX}/recipients/all`, { signal })
    .then(response => {
      const data = response?.data
      if (!isApiResponse(response) || (response.success && (!isRecord(data) || !Array.isArray(data.items)
        || !Number.isSafeInteger(data.total) || data.total !== data.items.length
        || data.total > MAX_SITE_MESSAGE_DELIVERIES || !data.items.every(isRecipient)
        || new Set(data.items.map(item => item.id)).size !== data.items.length))) {
        throw new Error('全部接收用户响应不完整，请重新选择')
      }
      return response
    })
}

/** 发送一次；网络结果不明确时由用户使用同一请求标识手动重试。 */
export function dispatchSiteMessages(payload: SiteMessageDispatchRequest, signal: AbortSignal) {
  return post<ApiResponse<SiteMessageDispatchResult>>(`${PREFIX}/batch`, payload, { signal }).then((response) => {
    const data = response?.data
    if (!isApiResponse(response) || (response.success && (!isRecord(data) || response.code !== 200
      || data.template_count !== payload.template_ids.length || data.recipient_count !== payload.recipient_ids.length
      || data.sent_count !== payload.template_ids.length * payload.recipient_ids.length))) {
      throw new Error('发送回执格式异常，暂未确认发送结果')
    }
    return response
  })
}
