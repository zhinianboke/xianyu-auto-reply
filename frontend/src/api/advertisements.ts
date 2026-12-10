/**
 * 广告管理API
 * 
 * 功能：
 * 1. 广告管理（管理员）：获取所有广告、复核、删除
 * 2. 广告申请（所有用户）：新建、修改、删除自己的广告
 */
import { get, post, put, del, patch } from '@/utils/request'
import type { ApiResponse } from '@/types'

const PREFIX = '/api/v1/advertisements'

export type AdvertisementType = 'carousel' | 'text' | 'home_carousel' | 'home_text'
export type AdvertisementPlacement = 'dashboard' | 'home'
export interface AdvertisementTypeOption {
  value: AdvertisementType
  label: string
  price_key: string
}
export interface AdvertisementStatusOption {
  value: string
  label: string
}

export interface Advertisement {
  id: number
  user_id: number
  /** 管理员列表中的真实申请用户信息；旧接口或用户不存在时允许为空。 */
  username?: string | null
  email?: string | null
  title: string
  content: string | null
  link: string | null
  expire_date: string | null
  image_url: string | null
  ad_type: AdvertisementType
  ad_type_label?: string
  months: number | null
  total_amount: string | null
  status: 'unpaid' | 'pending' | 'approved'
  /** 已生成支付订单或已复核的申请不可编辑。 */
  can_edit?: boolean
  /** 审核状态为待付款但当前不应再次下单时，展示服务端说明。 */
  payment_block_reason?: string
  created_at: string | null
  updated_at: string | null
  /** 广告来源：local-本站，remote-官方远程 */
  source?: 'local' | 'remote'
}

export interface AdListResponse {
  items: Advertisement[]
  total: number
  page: number
  page_size: number
}

export interface PublicAdsResponse {
  carousel: Advertisement[]
  text: Advertisement[]
}

// ==================== 公开接口（首页与仪表盘展示） ====================

/** 获取已复核的广告（公开接口） */
export const getPublicAds = async (placement: AdvertisementPlacement = 'dashboard'): Promise<ApiResponse & { data?: PublicAdsResponse }> => {
  return get(`${PREFIX}/public`, { params: { placement } })
}

/** 从后端数据字典读取类型中文名称和费用设置键。 */
export const getAdvertisementTypes = (): Promise<ApiResponse<AdvertisementTypeOption[]>> => get(`${PREFIX}/types`)

// ==================== 广告管理（管理员） ====================

/** 读取全部有效审核状态；数量和中文名称以服务端字典为准。 */
export const getAdvertisementStatuses = (): Promise<ApiResponse<AdvertisementStatusOption[]>> => get(`${PREFIX}/admin/statuses`)

/** 管理员分页查询广告，支持申请用户和仅未到期筛选。 */
export const getAllAds = async (params?: {
  page?: number
  page_size?: number
  status?: string
  ad_type?: string
  user_keyword?: string
  unexpired_only?: boolean
}): Promise<ApiResponse & { data?: AdListResponse }> => {
  const query = new URLSearchParams()
  if (params?.page) query.append('page', String(params.page))
  if (params?.page_size) query.append('page_size', String(params.page_size))
  if (params?.status) query.append('status', params.status)
  if (params?.ad_type) query.append('ad_type', params.ad_type)
  if (params?.user_keyword?.trim()) query.append('user_keyword', params.user_keyword.trim())
  if (params?.unexpired_only !== undefined) query.append('unexpired_only', String(params.unexpired_only))
  return get(`${PREFIX}/admin?${query.toString()}`)
}

/** 复核广告（管理员） */
export const approveAd = async (id: number): Promise<ApiResponse> => {
  return put(`${PREFIX}/admin/${id}/approve`)
}

/** 取消复核（管理员） */
export const rejectAd = async (id: number): Promise<ApiResponse> => {
  return put(`${PREFIX}/admin/${id}/reject`)
}

/** 删除广告（管理员） */
export const deleteAdAdmin = async (id: number): Promise<ApiResponse> => {
  return del(`${PREFIX}/admin/${id}`)
}

export interface AdvertisementAdminUpdate {
  title?: string
  ad_type?: string
  content?: string | null
  link?: string | null
  expire_date?: string | null
  image_url?: string | null
  status?: string
}

/** 仅更新已修改字段；选填字段传 null 表示清空。 */
export const updateAdAdmin = (id: number, data: AdvertisementAdminUpdate): Promise<ApiResponse> => patch(`${PREFIX}/admin/${id}`, data)

// ==================== 广告申请（所有用户） ====================

/** 获取我的广告列表 */
export const getMyAds = async (params?: {
  page?: number
  page_size?: number
}): Promise<ApiResponse & { data?: AdListResponse }> => {
  const query = new URLSearchParams()
  if (params?.page) query.append('page', String(params.page))
  if (params?.page_size) query.append('page_size', String(params.page_size))
  return get(`${PREFIX}?${query.toString()}`)
}

/** 获取各广告类型的单月价格 */
export const getAdPrices = async (): Promise<ApiResponse & { data?: Record<string, string> }> => {
  return get(`${PREFIX}/prices`)
}

/** 新建广告申请 */
export const createAd = async (data: {
  title: string
  ad_type: string
  months: number
  content?: string
  link?: string
  image_url?: string
}): Promise<ApiResponse> => {
  const query = new URLSearchParams()
  query.append('title', data.title)
  query.append('ad_type', data.ad_type)
  query.append('months', String(data.months))
  if (data.content) query.append('content', data.content)
  if (data.link) query.append('link', data.link)
  if (data.image_url) query.append('image_url', data.image_url)
  return post(`${PREFIX}?${query.toString()}`)
}

/** 修改我的广告 */
export const updateMyAd = async (id: number, data: {
  title: string
  ad_type: string
  months: number
  content?: string
  link?: string
  image_url?: string
}): Promise<ApiResponse> => {
  const query = new URLSearchParams()
  query.append('title', data.title)
  query.append('ad_type', data.ad_type)
  query.append('months', String(data.months))
  if (data.content) query.append('content', data.content)
  if (data.link) query.append('link', data.link)
  if (data.image_url) query.append('image_url', data.image_url)
  return put(`${PREFIX}/${id}?${query.toString()}`)
}

/** 删除我的广告 */
export const deleteMyAd = async (id: number): Promise<ApiResponse> => {
  return del(`${PREFIX}/${id}`)
}

/** 创建广告付款订单 */
export const createAdPayment = async (adId: number, payType?: string): Promise<ApiResponse & { data?: {
  order_no: string
  amount: string
  ad_id: number
  paid?: boolean
  channel: 'alipay' | 'zzcode'
  pay_type?: string | null
  pay_target_kind?: 'qrcode' | 'payurl' | 'urlscheme' | null
  qr_code?: string | null
  pay_url?: string | null
} }> => {
  const query = payType ? `?pay_type=${encodeURIComponent(payType)}` : ''
  return post(`${PREFIX}/${adId}/pay${query}`)
}

/** 轮询广告付款状态 */
export const checkAdPaymentStatus = async (adId: number, orderNo: string): Promise<ApiResponse & { data?: { status: string; paid?: boolean; amount?: string } }> => {
  return post(`${PREFIX}/${adId}/pay/notify?order_no=${encodeURIComponent(orderNo)}`)
}
