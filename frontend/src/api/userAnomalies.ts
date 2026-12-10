/** 管理员全用户异常检查API：真实结果校验、中文失败及后端分页。 */
import type { ApiResponse } from '@/types'
import { get } from '@/utils/request'
import { isApiResponse } from '@/utils/apiResponse'

export interface UserAnomaly {
  user_id: number
  username: string
  email: string | null
  anomaly_type: string
  anomaly_type_label: string
  balance: string
  flow_balance: string
  difference: string
  total_income: string
  total_expense: string
  total_fee: string
  flow_count: number
}

export interface UserAnomalyPage {
  items: UserAnomaly[]
  total: number
  checked_users: number
  page: number
  page_size: number
  pages: number
  started_at: string
  checked_at: string
  types: Array<{ value: string; label: string }>
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  Boolean(value && typeof value === 'object' && !Array.isArray(value))
const isCount = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
const isMoney = (value: unknown): value is string =>
  typeof value === 'string' && /^-?\d+\.\d{2,}$/.test(value)

/** 校验全量检查人数、分页及每条真实金额；缺字段不能伪装为“无异常”。 */
export function isUserAnomalyPage(value: unknown): value is UserAnomalyPage {
  if (!isRecord(value) || !Array.isArray(value.items) || !Array.isArray(value.types)
    || !isCount(value.total) || !isCount(value.checked_users) || value.total > value.checked_users
    || !isCount(value.page) || value.page < 1 || !isCount(value.page_size) || value.page_size < 1 || value.page_size > 100
    || !isCount(value.pages) || value.pages !== Math.ceil(value.total / value.page_size)
    || value.items.length !== Math.min(value.page_size, Math.max(0, value.total - (value.page - 1) * value.page_size))
    || typeof value.started_at !== 'string' || typeof value.checked_at !== 'string'
    || !value.types.length || !value.types.every((item: unknown) => isRecord(item)
      && typeof item.value === 'string' && item.value.trim() && typeof item.label === 'string' && item.label.trim())) return false
  const types = value.types
  return value.items.every((item: unknown) => isRecord(item)
    && isCount(item.user_id) && item.user_id > 0 && typeof item.username === 'string'
    && (item.email === null || typeof item.email === 'string')
    && typeof item.anomaly_type === 'string' && typeof item.anomaly_type_label === 'string'
    && types.some((option: unknown) => isRecord(option)
      && option.value === item.anomaly_type && option.label === item.anomaly_type_label)
    && ['balance', 'flow_balance', 'difference', 'total_income', 'total_expense', 'total_fee'].every(key => isMoney(item[key]))
    && isCount(item.flow_count))
}

/** 每次请求重新核对所有用户，不传登录日志或用户列表筛选条件。 */
export const getUserAnomalies = (page: number, pageSize: number): Promise<ApiResponse<UserAnomalyPage>> =>
  get<ApiResponse<UserAnomalyPage>>('/api/v1/admin/users/anomalies', { params: { page, page_size: pageSize } }).then(response => {
    if (!isApiResponse(response) || (response.success && !isUserAnomalyPage(response.data))) {
      throw new Error('异常用户检查响应不完整或格式异常，请重新检查')
    }
    return response
  })
