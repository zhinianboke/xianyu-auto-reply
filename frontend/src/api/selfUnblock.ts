/** 公开自助解封接口：金额由服务端配置决定，订单查询使用独立凭证。 */
import { get, post } from '@/utils/request'
import type { ApiResponse, ZzcodePayType } from '@/types'
import type { PaymentOptions, RechargeData } from './payment'

const PREFIX = '/api/v1/payment/self-unblock'
export interface UnblockIdentity { username: string; email: string }
export interface UnblockOptions extends PaymentOptions { amount: string }
export interface UnblockPayment extends Omit<RechargeData, 'order_id'> {
  account_enabled: boolean
  result_message: string | null
}
export interface UnblockOrder extends UnblockPayment { query_token: string }

export const getUnblockOptions = (signal?: AbortSignal): Promise<ApiResponse<UnblockOptions>> =>
  get(`${PREFIX}/options`, { signal })
export const checkUnblockIdentity = (identity: UnblockIdentity): Promise<ApiResponse<UnblockIdentity>> => post(`${PREFIX}/check`, identity)
export const createUnblockOrder = (identity: UnblockIdentity, payType?: ZzcodePayType): Promise<ApiResponse<UnblockOrder>> =>
  post(`${PREFIX}/orders`, { ...identity, pay_type: payType || null })
export const getUnblockStatus = (orderNo: string, token: string, signal?: AbortSignal): Promise<ApiResponse<UnblockPayment>> =>
  get(`${PREFIX}/orders/${encodeURIComponent(orderNo)}`, { signal, headers: { 'X-Unblock-Token': token } })
