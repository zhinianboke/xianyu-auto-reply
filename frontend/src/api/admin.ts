import { del, get, post, put } from '@/utils/request'
import { ApiBusinessError } from '@/utils/apiError'
import type { ApiResponse, User, UserRole, UserStatus } from '@/types'

// API前缀
const ADMIN_PREFIX = '/api/v1/admin'
const API_PREFIX = '/api/v1'

// ========== 用户管理 ==========

export interface AdminUserApiItem {
  id: number
  username: string
  email?: string
  phone?: string
  role?: UserRole
  status?: UserStatus
  is_admin: boolean
  account_limit?: number | null
  cookie_count?: number
  card_count?: number
  balance?: string | null
  expire_at?: string | null
  created_at?: string | null
  last_login_at?: string | null
}

export interface UserRoleOption {
  value: UserRole
  label: string
}

export interface UserStatusOption {
  value: UserStatus
  label: string
  enabled: boolean
}

export interface CreateAdminUserPayload {
  username: string
  email: string
  phone?: string
  password: string
  role: UserRole
  status: UserStatus
  account_limit: number | null
  // 到期日（北京时间，格式 'YYYY-MM-DDTHH:MM:SS'）。null 表示永不过期。
  expire_at?: string | null
}

export interface UpdateAdminUserPayload {
  username?: string
  email?: string
  phone?: string
  password?: string
  role?: UserRole
  status?: UserStatus
  account_limit?: number | null
  // 到期日（北京时间，格式 'YYYY-MM-DDTHH:MM:SS'）。显式传 null 表示清空到期日。
  expire_at?: string | null
}

const mapAdminUser = (user: AdminUserApiItem): User => ({
  user_id: user.id,
  username: user.username,
  email: user.email,
  phone: user.phone,
  role: user.role,
  status: user.status,
  is_admin: user.is_admin,
  account_limit: user.account_limit,
  balance: user.balance,
  expire_at: user.expire_at,
  created_at: user.created_at,
  last_login_at: user.last_login_at,
})

export interface AdminUserListParams {
  page?: number
  pageSize?: number
  username?: string
  email?: string
  role?: UserRole | ''
  status?: UserStatus | ''
  balanceNotZero?: boolean
}

type AdminUserListResult =
  | { success: true; data: User[]; total: number; total_balance?: string; roles?: UserRoleOption[]; statuses?: UserStatusOption[]; message?: string }
  | { success: false; message?: string }

/** 查询用户列表，可在筛选切换或页面关闭时取消旧请求。 */
export const getUsers = async (params?: AdminUserListParams, signal?: AbortSignal): Promise<AdminUserListResult> => {
  const query = new URLSearchParams()
  const page = params?.page || 1
  const pageSize = params?.pageSize || 20
  const offset = (page - 1) * pageSize
  query.set('limit', String(pageSize))
  query.set('offset', String(offset))
  // 用户名筛选条件，仅在有值时附加
  const username = params?.username?.trim()
  if (username) {
    query.set('username', username)
  }
  const email = params?.email?.trim()
  if (email) {
    query.set('email', email)
  }
  if (params?.role) {
    query.set('role', params.role)
  }
  if (params?.status) {
    query.set('status', params.status)
  }
  if (params?.balanceNotZero) {
    query.set('balance_not_zero', 'true')
  }

  const result = await get<{ success: boolean; message?: string; users?: AdminUserApiItem[]; total?: number; total_balance?: string; roles?: UserRoleOption[]; statuses?: UserStatusOption[] }>(`${ADMIN_PREFIX}/users?${query.toString()}`, { signal })
  if (result?.success === false) return { success: false, message: result.message }
  if (result?.success !== true || !Array.isArray(result.users) || typeof result.total !== 'number'
    || !Number.isSafeInteger(result.total) || result.total < 0) {
    return { success: false, message: '用户列表响应不完整，请刷新重试' }
  }
  const users = result.users.map(mapAdminUser)
  return { success: true, data: users, total: result.total, total_balance: result.total_balance, roles: result.roles, statuses: result.statuses, message: result.message }
}

export const addUser = (payload: CreateAdminUserPayload): Promise<ApiResponse<{ user: AdminUserApiItem }>> => {
  return post(`${ADMIN_PREFIX}/users`, payload)
}

export const updateUser = (userId: number, payload: UpdateAdminUserPayload): Promise<ApiResponse<{ user: AdminUserApiItem }>> => {
  return put(`${ADMIN_PREFIX}/users/${userId}`, payload)
}

// 停用用户
export const deleteUser = (userId: number): Promise<ApiResponse> => {
  return del(`${ADMIN_PREFIX}/users/${userId}`)
}

// 管理员手动调整用户余额（正数充值 / 负数扣减）
export interface AdminRechargeResult {
  balance_before: string
  balance_after: string
  amount: string
}

export const rechargeUser = (
  userId: number,
  payload: { amount: string; remark?: string },
): Promise<ApiResponse<AdminRechargeResult>> => {
  return post(`${ADMIN_PREFIX}/users/${userId}/recharge`, payload)
}

// ========== 系统日志 ==========

export interface SystemLog {
  id: string
  level: 'info' | 'warning' | 'error'
  message: string
  module: string
  created_at: string
}

// 获取系统日志
export const getSystemLogs = async (params?: { page?: number; limit?: number; level?: string }): Promise<{ success: boolean; data?: SystemLog[]; total?: number }> => {
  const query = new URLSearchParams()
  if (params?.page) query.set('page', String(params.page))
  if (params?.limit) query.set('lines', String(params.limit))  // 后端用 lines 参数
  if (params?.level) query.set('level', params.level.toUpperCase())
  const result = await get<{ logs?: string[]; total?: number }>(`${ADMIN_PREFIX}/logs?${query.toString()}`)
  // 后端返回 { logs: [...] } 格式，转换为 SystemLog 数组
  const logs: SystemLog[] = (result.logs || []).map((log, index) => ({
    id: String(index),
    level: log.includes('ERROR') ? 'error' : log.includes('WARNING') ? 'warning' : 'info',
    message: log,
    module: 'system',
    created_at: new Date().toISOString(),
  }))
  return { success: true, data: logs, total: result.total }
}

// 清空系统日志
export const clearSystemLogs = (): Promise<ApiResponse> => {
  return post(`${ADMIN_PREFIX}/logs/clear`)
}

// 测试远程过滑块服务连通性（服务端代理，规避跨域）
export const testRemoteSliderSolve = async (
  url: string,
  secret_key: string,
): Promise<ApiResponse> => {
  return post(`${API_PREFIX}/captcha/slider-solve/test`, { url, secret_key })
}

// 读取远程过滑块全局配置（仅管理员）
export const getRemoteCaptchaConfig = async (): Promise<ApiResponse<{
  url: string
  secret_key: string
  pass_cookies: boolean
  block_remote_calls: boolean
  local_weight: number
  remote_weight: number
  remote_processing_max: number
  remote_cooldown_seconds: number
}>> => {
  return get(`${API_PREFIX}/captcha/remote-config`)
}

// 保存远程过滑块全局配置（仅管理员）
// local_weight / remote_weight：real_mouse 过滑块本地/远程排队权重（>=0），多来源同时排队时按比例放行
export const saveRemoteCaptchaConfig = async (
  url: string,
  secret_key: string,
  pass_cookies: boolean,
  block_remote_calls: boolean,
  local_weight: number,
  remote_weight: number,
  remote_processing_max: number,
  remote_cooldown_seconds: number,
): Promise<ApiResponse> => {
  return put(`${API_PREFIX}/captcha/remote-config`, {
    url,
    secret_key,
    pass_cookies,
    block_remote_calls,
    local_weight,
    remote_weight,
    remote_processing_max,
    remote_cooldown_seconds,
  })
}

// ========== 风控日志 ==========

export interface RiskLog {
  id: string
  cookie_id: string
  risk_type: string
  message: string
  processing_result: string
  processing_status: string
  captcha_engine: string | null
  call_type: string | null
  call_user: string | null
  error_message: string | null
  created_at: string
  updated_at: string
}

// 获取风控日志
export const getRiskLogs = async (params?: {
  page?: number
  pageSize?: number
  cookie_id?: string
  start_date?: string
  end_date?: string
  processing_status?: string
  call_type?: string
  call_user?: string
}): Promise<{ success: boolean; data?: RiskLog[]; total?: number; message?: string }> => {
  const query = new URLSearchParams()
  const page = params?.page || 1
  const pageSize = params?.pageSize || 20
  const offset = (page - 1) * pageSize
  query.set('limit', String(pageSize))
  query.set('offset', String(offset))
  if (params?.cookie_id) query.set('cookie_id', params.cookie_id)
  if (params?.start_date) query.set('start_date', params.start_date)
  if (params?.end_date) query.set('end_date', params.end_date)
  if (params?.processing_status) query.set('processing_status', params.processing_status)
  if (params?.call_type) query.set('call_type', params.call_type)
  if (params?.call_user) query.set('call_user', params.call_user)
  const result = await get<{ success: boolean; message?: string; data?: Array<{
    id: number
    cookie_id: string
    event_type: string
    event_description: string
    processing_result: string
    processing_status: string
    captcha_engine: string | null
    call_type: string | null
    call_user: string | null
    error_message: string | null
    created_at: string
    updated_at: string
    cookie_name: string
  }>; total?: number }>(`${API_PREFIX}/risk-control-logs?${query.toString()}`)
  // 转换后端格式为前端格式
  const logs: RiskLog[] = (result.data || []).map(item => ({
    id: String(item.id),
    cookie_id: item.cookie_id || item.cookie_name,
    risk_type: item.event_type,
    message: item.event_description || '',
    processing_result: item.processing_result || '',
    processing_status: item.processing_status || '',
    captcha_engine: item.captcha_engine ?? null,
    call_type: item.call_type ?? null,
    call_user: item.call_user ?? null,
    error_message: item.error_message,
    created_at: item.created_at,
    updated_at: item.updated_at,
  }))
  return { success: Boolean(result.success), data: logs, total: result.total, message: result.message }
}

export interface LocalSliderConfig {
  enabled: boolean
}

// 读取“本机滑块不处理”开关（仅管理员）
export const getLocalSliderConfig = async (): Promise<ApiResponse<LocalSliderConfig>> => {
  return get(`${API_PREFIX}/risk-control-logs/local-slider-config`)
}

// 实时更新“本机滑块不处理”开关（仅管理员）
export const updateLocalSliderConfig = async (enabled: boolean): Promise<ApiResponse<LocalSliderConfig>> => {
  return put(`${API_PREFIX}/risk-control-logs/local-slider-config`, { enabled })
}

// 清空风控日志
export const clearRiskLogs = async (cookieId?: string): Promise<ApiResponse> => {
  const query = cookieId ? `?cookie_id=${cookieId}` : ''
  return del(`${ADMIN_PREFIX}/risk-control-logs${query}`)
}

// 清空处理中的风控日志（仅删除 processing_status=processing 的记录）
export const clearProcessingRiskLogs = async (): Promise<ApiResponse> => {
  return del(`${ADMIN_PREFIX}/risk-control-logs?processing_status=processing`)
}

// 当日风控成功率（含总体 / 本机 / 远程三个维度）
export interface RiskTodaySuccessRate {
  date: string
  total: number
  success: number
  rate: number
  local_total: number
  local_success: number
  local_rate: number
  remote_total: number
  remote_success: number
  remote_rate: number
  processing: number
  local_processing: number
  remote_processing: number
}

// 获取当日风控成功率（当日成功记录数 / 当日总记录数）
export const getRiskTodaySuccessRate = async (): Promise<{ success: boolean; data?: RiskTodaySuccessRate; message?: string }> => {
  return get<{ success: boolean; data?: RiskTodaySuccessRate; message?: string }>(`${API_PREFIX}/risk-control-logs/today-success-rate`)
}

// ========== 账号登录日志 ==========

export interface AccountLoginLog {
  id: number
  cookie_id: string
  username: string | null
  trigger_reason: string | null
  login_status: string
  failure_reason: string | null
  error_message: string | null
  updated_cookie_names: string | null
  duration_ms: number | null
  account_status: string
  disable_reason: string | null
  created_at: string
}

// 获取账号登录日志
export const getAccountLoginLogs = async (params?: {
  page?: number
  pageSize?: number
  cookie_id?: string
  start_date?: string
  end_date?: string
  login_status?: string
}): Promise<{ success: boolean; data?: AccountLoginLog[]; total?: number; message?: string }> => {
  const query = new URLSearchParams()
  const page = params?.page || 1
  const pageSize = params?.pageSize || 20
  const offset = (page - 1) * pageSize
  query.set('limit', String(pageSize))
  query.set('offset', String(offset))
  if (params?.cookie_id) query.set('cookie_id', params.cookie_id)
  if (params?.start_date) query.set('start_date', params.start_date)
  if (params?.end_date) query.set('end_date', params.end_date)
  if (params?.login_status) query.set('login_status', params.login_status)
  const result = await get<{
    success: boolean
    message?: string
    data?: AccountLoginLog[]
    total?: number
  }>(`${API_PREFIX}/account-login-logs?${query.toString()}`)
  return {
    success: Boolean(result.success),
    data: result.data || [],
    total: result.total,
    message: result.message,
  }
}

// 清理账号登录日志
// - 不传 days  => 清空全部
// - 传 days=10 => 仅删除 10 天前的日志（保留近 10 天）
// - cookieId   => 仅清理该账号的日志
export const clearAccountLoginLogs = async (params?: {
  days?: number
  cookieId?: string
}): Promise<ApiResponse> => {
  const query = new URLSearchParams()
  if (params?.days !== undefined && params.days !== null) query.set('days', String(params.days))
  if (params?.cookieId) query.set('cookie_id', params.cookieId)
  const qs = query.toString()
  return del(`${ADMIN_PREFIX}/account-login-logs${qs ? `?${qs}` : ''}`)
}

// ========== 数据管理 ==========

// 获取表数据
export interface TableData {
  success: boolean
  data: Record<string, unknown>[]
  columns: string[]
  count: number
}

export const getTableData = async (tableName: string): Promise<TableData> => {
  return get<TableData>(`${ADMIN_PREFIX}/data/${tableName}`)
}

// 清空表数据
export const clearTableData = (tableName: string): Promise<ApiResponse> => {
  return del(`${ADMIN_PREFIX}/data/${tableName}`)
}

// ========== 管理员统计 ==========

export interface AdminStats {
  total_users: number
  total_cookies: number
  total_cards: number
  total_keywords: number
  total_orders: number
  today_reply_count: number
  yesterday_reply_count: number
  active_cookies: number
  online_cookies: number | null  // 查询失败时保留未知状态
  online_cookies_message?: string
  password_configured: number  // 已配置账号密码数
  current_user_account_limit: number | null
  current_user_used_account_count: number
  current_user_remaining_account_count: number | null
}

export interface TodayStats {
  today_users: number
  today_accounts: number
  today_orders: number
  today_shipped: number
  today_pending: number
  today_amount: number
  today_agent_orders: number
}

/** 读取现有扁平统计响应，空响应或业务失败统一交给调用方展示。 */
async function getDashboardStats<T>(path: string, fallback: string): Promise<T> {
  const response = await get<(T & Pick<ApiResponse, 'success' | 'message' | 'code'>) | null>(`${ADMIN_PREFIX}${path}`)
  if (response?.success !== true) {
    throw new ApiBusinessError(response?.message || fallback, response?.code)
  }
  return response
}

export const getAdminStats = () => getDashboardStats<AdminStats>('/stats', '加载管理员统计失败')

export const getTodayStats = () => getDashboardStats<TodayStats>('/stats/today', '加载今日统计失败')
