/** 代理订单 API：共享订单号、状态、分页参数，沿用现有分销订单接口。 */
import type { ApiResponse } from '@/types'
import { get } from '@/utils/request'

export interface AgentOrder {
  id: number
  order_no: string
  item_id: string
  card_id: number
  card_name?: string
  dock_record_id: number
  dock_name?: string
  dock_level: number
  sale_price: string
  dock_price: string
  card_price?: string
  level2_cost?: string
  profit: string
  fee_amount?: string
  fee_payer?: string
  owner_user_id?: number
  owner_name?: string
  delivery_content?: string
  buyer_id?: string
  user_id?: number
  user_name?: string
  dealer_user_id?: number
  dealer_name?: string
  upstream_user_id?: number
  upstream_name?: string
  status: string
  settle_remark?: string
  source?: string  // 来源：pickup-提货，order-闲鱼订单
  created_at?: string
  updated_at?: string
}

export interface AgentOrderListResponse {
  list: AgentOrder[]
  total: number
  page: number
  page_size: number
  total_pages: number
  /** 后端实际应用的订单号；未按订单号查询时不返回。 */
  order_no?: string
}

/** 清除首尾空白，兼容后端也会剥离的控制空白字符。 */
export function normalizeAgentOrderNo(value: string): string {
  return value.replace(/^[\s\u0085\u001c-\u001f]+|[\s\u0085\u001c-\u001f]+$/g, '')
}

/** 查询指定列表；空订单号不发送，保留旧客户端的查询行为。 */
const getAgentOrders = (
  scope: 'my' | 'upstream',
  page: number,
  pageSize: number,
  status: string,
  orderNo: string,
  signal?: AbortSignal,
): Promise<ApiResponse<AgentOrderListResponse | null>> => {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) })
  const normalized = normalizeAgentOrderNo(orderNo)
  if (status) params.set('status', status)
  if (normalized) params.set('order_no', normalized)
  return get(`/api/v1/distribution/agent-orders/${scope}?${params.toString()}`, { signal })
}

/** 获取我作为分销商发出的订单。 */
export const getMyAgentOrders = (page = 1, pageSize = 20, status = '', orderNo = '', signal?: AbortSignal) =>
  getAgentOrders('my', page, pageSize, status, orderNo, signal)

/** 获取我作为上游的订单。 */
export const getUpstreamAgentOrders = (page = 1, pageSize = 20, status = '', orderNo = '', signal?: AbortSignal) =>
  getAgentOrders('upstream', page, pageSize, status, orderNo, signal)

// 获取代理订单明细
export const getAgentOrderDetail = (
  orderId: number,
): Promise<{ success: boolean; message?: string; data?: AgentOrder }> => {
  return get(`/api/v1/distribution/agent-orders/detail/${orderId}`)
}
