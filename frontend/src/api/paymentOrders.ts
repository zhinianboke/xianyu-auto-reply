/** 管理员付款订单只读API：保留后端中文错误和真实分页，日期空值明确表示不筛选。 */
import type { ApiResponse } from '@/types'
import { get } from '@/utils/request'
import { isApiResponse } from '@/utils/apiResponse'

export interface PaymentOrder {
  order_no: string
  trade_no: string | null
  username: string | null
  email: string | null
  amount: string
  order_type: string
  channel: string
  pay_type: string | null
  status: string
  created_at: string | null
  paid_at: string | null
}

export interface PaymentOrderFilters {
  keyword?: string
  order_type?: string
  channel?: string
  pay_type?: string
  status?: string
  start_date?: string
  end_date?: string
}

export interface PaymentOrderOption { value: string; label: string; enabled: boolean }
export interface PaymentOrderPage {
  items: PaymentOrder[]
  total: number
  page: number
  page_size: number
  pages: number
  dictionaries: Record<string, PaymentOrderOption[]>
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  Boolean(value && typeof value === 'object' && !Array.isArray(value))

/** 校验真实列表及字典字段；格式异常必须报错，不能转换为空列表。 */
export function isPaymentOrderPage(value: unknown): value is PaymentOrderPage {
  return isRecord(value) && Array.isArray(value.items) && isRecord(value.dictionaries)
    && ['total', 'pages'].every((key) => Number.isSafeInteger(value[key]) && Number(value[key]) >= 0)
    && Number.isSafeInteger(value.page) && Number(value.page) > 0
    && Number.isSafeInteger(value.page_size) && [10, 20, 50, 100].includes(Number(value.page_size))
    && ['payment_order_type', 'payment_channel', 'zzcode_pay_type', 'payment_order_status'].every((key) => {
      const options = (value.dictionaries as Record<string, unknown>)[key]
      return Array.isArray(options) && options.length > 0 && options.every((option: unknown) =>
        isRecord(option) && typeof option.value === 'string' && typeof option.label === 'string'
        && typeof option.enabled === 'boolean')
    })
    && value.items.every((item: unknown) => isRecord(item)
      && ['order_no', 'amount', 'order_type', 'channel', 'status'].every((key) => typeof item[key] === 'string')
      && ['trade_no', 'username', 'email', 'pay_type', 'created_at', 'paid_at'].every((key) =>
        item[key] === null || typeof item[key] === 'string'))
}

/** 获取管理员订单分页；清空日期后仍发送空字符串，避免被后端默认当天覆盖。 */
export const getPaymentOrders = (page: number, pageSize: number, filters: PaymentOrderFilters) =>
  get<ApiResponse<PaymentOrderPage>>('/api/v1/admin/payment-orders', { params: {
    ...filters, page, page_size: pageSize, keyword: filters.keyword?.trim() || '',
    start_date: filters.start_date || '', end_date: filters.end_date || '',
  } }).then((response) => {
    if (!isApiResponse(response) || (response.success && !isPaymentOrderPage(response.data))) {
      throw new Error('付款订单响应不完整或格式异常，请重新查询')
    }
    return response
  })
