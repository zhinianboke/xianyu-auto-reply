/** 管理员仪表盘按统计来源独立读取数据。 */
import { get } from '@/utils/request'
import { ApiBusinessError } from '@/utils/apiError'
import type { ApiResponse } from '@/types'

interface ReplyStats {
  today_reply_count: number
  yesterday_reply_count: number
}

export interface AdminDashboardData {
  accounts: { total_cookies: number; active_cookies: number; password_configured: number; today_accounts: number }
  keywords: { total_keywords: number; active_keywords: number }
  'all-orders': { all_orders: number }
  'effective-orders': { total_orders: number }
  users: { total_users: number; today_users: number }
  cards: { total_cards: number }
  replies: ReplyStats
  'personal-replies': ReplyStats
  limits: { account_limit: number | null; used_count: number; remaining_count: number | null }
  online: { online_cookies: number }
  'today-orders': { today_orders: number; today_shipped: number; today_pending: number; today_amount: number }
  'today-agent-orders': { today_agent_orders: number }
}

export const ADMIN_DASHBOARD_SECTIONS = [
  'accounts', 'keywords', 'all-orders', 'effective-orders', 'users', 'cards', 'replies', 'personal-replies',
  'limits', 'online', 'today-orders', 'today-agent-orders',
] as const satisfies readonly (keyof AdminDashboardData)[]

export type AdminDashboardSection = typeof ADMIN_DASHBOARD_SECTIONS[number]
export type AdminDashboardResults = Partial<AdminDashboardData>

const SECTION_FIELDS: Record<AdminDashboardSection, readonly string[]> = {
  accounts: ['total_cookies', 'active_cookies', 'password_configured', 'today_accounts'],
  keywords: ['total_keywords', 'active_keywords'],
  'all-orders': ['all_orders'],
  'effective-orders': ['total_orders'],
  users: ['total_users', 'today_users'],
  cards: ['total_cards'],
  replies: ['today_reply_count', 'yesterday_reply_count'],
  'personal-replies': ['today_reply_count', 'yesterday_reply_count'],
  limits: ['account_limit', 'used_count', 'remaining_count'],
  online: ['online_cookies'],
  'today-orders': ['today_orders', 'today_shipped', 'today_pending', 'today_amount'],
  'today-agent-orders': ['today_agent_orders'],
}

/** 读取一组统计，业务失败与无效响应保留真实错误消息。 */
export async function getAdminDashboardSection<Section extends AdminDashboardSection>(
  section: Section,
  signal?: AbortSignal,
): Promise<AdminDashboardData[Section]> {
  const response = await get<ApiResponse<AdminDashboardData[Section]> | null>(
    `/api/v1/admin/stats/${section}`, { signal },
  )
  if (response?.success !== true || !response.data || typeof response.data !== 'object' || Array.isArray(response.data)) {
    throw new ApiBusinessError(response?.message || '加载管理员统计失败', response?.code)
  }
  const values = response.data as unknown as Record<string, unknown>
  const complete = SECTION_FIELDS[section].every(field => {
    const value = values[field]
    if (section === 'limits' && field !== 'used_count' && value === null) return true
    if (section === 'today-orders' && field === 'today_amount') {
      return typeof value === 'number' && Number.isFinite(value)
    }
    return typeof value === 'number' && Number.isInteger(value) && value >= 0
  })
  if (!complete) throw new ApiBusinessError('管理员统计响应不完整，请刷新重试')
  return response.data
}
