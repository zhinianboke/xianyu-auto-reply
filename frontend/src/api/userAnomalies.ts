/** 管理员全用户异常检查API：真实结果校验、中文失败及后端分页。 */
import type { ApiResponse } from '@/types'
import { get } from '@/utils/request'
import { isApiResponse } from '@/utils/apiResponse'

export interface UserAnomalyType {
  value: string
  label: string
}

export interface UserAnomaly {
  user_id: number
  username: string
  email: string | null
  anomaly_type: string
  anomaly_type_label: string
  anomaly_types?: UserAnomalyType[]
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
  anomaly_type?: string | null
  page: number
  page_size: number
  pages: number
  started_at: string
  checked_at: string
  types: UserAnomalyType[]
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  Boolean(value && typeof value === 'object' && !Array.isArray(value))
const isCount = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
const isMoney = (value: unknown): value is string =>
  typeof value === 'string' && /^-?\d+\.\d{2,}$/.test(value)
const isAnomalyType = (value: unknown): value is UserAnomalyType =>
  isRecord(value) && typeof value.value === 'string' && value.value.trim().length > 0
  && typeof value.label === 'string' && value.label.trim().length > 0

/** 校验全量检查人数、分页及每条真实金额；缺字段不能伪装为“无异常”。 */
export function isUserAnomalyPage(value: unknown): value is UserAnomalyPage {
  if (!isRecord(value) || !Array.isArray(value.items) || !Array.isArray(value.types)
    || !isCount(value.total) || !isCount(value.checked_users) || value.total > value.checked_users
    || !isCount(value.page) || value.page < 1 || !isCount(value.page_size) || value.page_size < 1 || value.page_size > 100
    || !isCount(value.pages) || value.pages !== Math.ceil(value.total / value.page_size)
    || value.items.length !== Math.min(value.page_size, Math.max(0, value.total - (value.page - 1) * value.page_size))
    || typeof value.started_at !== 'string' || typeof value.checked_at !== 'string'
    || !value.types.length || !value.types.every(isAnomalyType)) return false
  const labels = new Map(value.types.map(type => [type.value, type.label]))
  const selectedType = value.anomaly_type
  if (labels.size !== value.types.length
    || (selectedType != null && (typeof selectedType !== 'string' || !labels.has(selectedType)))) return false
  const userIds = new Set<number>()
  return value.items.every((item: unknown) => {
    if (!isRecord(item) || !isCount(item.user_id) || item.user_id === 0 || userIds.has(item.user_id)
      || typeof item.username !== 'string' || (item.email !== null && typeof item.email !== 'string')
      || typeof item.anomaly_type !== 'string' || typeof item.anomaly_type_label !== 'string'
      || labels.get(item.anomaly_type) !== item.anomaly_type_label
      || !['balance', 'flow_balance', 'difference', 'total_income', 'total_expense', 'total_fee'].every(key => isMoney(item[key]))
      || !isCount(item.flow_count)) return false
    userIds.add(item.user_id)
    const matched = item.anomaly_types
    // 兼容仅返回单个异常类型的旧版后端；新版多类型结果必须完整且与字典一致。
    if (selectedType != null && (item.anomaly_type !== selectedType
      || !Array.isArray(matched) || matched.length !== 1)) return false
    if (matched === undefined) return labels.size === 1
    return Array.isArray(matched) && matched.length > 0
      && matched.every(type => isAnomalyType(type) && labels.get(type.value) === type.label)
      && matched[0].value === item.anomaly_type
      && new Set(matched.map(type => type.value)).size === matched.length
  })
}

/** 每次请求重新核对所有用户，不传登录日志或用户列表筛选条件。 */
export const getUserAnomalies = (page: number, pageSize: number, anomalyType?: string): Promise<ApiResponse<UserAnomalyPage>> =>
  get<ApiResponse<UserAnomalyPage>>('/api/v1/admin/users/anomalies', {
    params: { page, page_size: pageSize, ...(anomalyType ? { anomaly_type: anomalyType } : {}) },
  }).then(response => {
    if (!isApiResponse(response) || (response.success && !isUserAnomalyPage(response.data))) {
      throw new Error('异常用户检查响应不完整或格式异常，请重新检查')
    }
    // 仅凭当前页条目不能确认筛选生效（该页可能恰好全是同一类型）。
    if (response.success && (response.data?.anomaly_type ?? '') !== (anomalyType ?? '')) {
      throw new Error('异常用户结果未按所选类型筛选，请检查后端版本并重新查询')
    }
    return response
  })
