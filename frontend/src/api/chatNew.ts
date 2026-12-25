/**
 * 在线聊天(新) API接口
 *
 * 提供账号连接管理、会话列表、聊天记录等接口，
 * 以及 WebSocket 实时消息推送连接
 */
import { del, get, post, put } from '@/utils/request'
import { ApiBusinessError } from '@/utils/apiError'

const PREFIX = '/api/v1/chat-new'

/** 统一历史分页格式；兼容后端透传的十进制整数字符串，不把无效响应当作末页。 */
function normalizeHistoryPagination(data: { hasMore: unknown; nextCursor: unknown }) {
  const flag = data.hasMore
  const hasMore = flag === true || flag === 1 || flag === '1'
  if (!hasMore && flag !== false && flag !== 0 && flag !== '0') {
    throw new Error('聊天分页状态异常，请重试')
  }
  const rawCursor = data.nextCursor
  const cursor = typeof rawCursor === 'string' && /^[0-9]+$/.test(rawCursor)
    ? Number(rawCursor) : rawCursor
  const nextCursor = typeof cursor === 'number' && Number.isSafeInteger(cursor) && cursor >= 0 ? cursor : null
  if (hasMore && nextCursor === null) throw new Error('聊天分页游标异常，请重试补偿')
  return { hasMore, nextCursor }
}


// ==================== 类型定义 ====================

/** 可用账号 */
export interface ChatAccount {
  account_id: string
  display_name: string
  remark: string
  connected: boolean
  status: string
  /** 所属用户（管理员查看时返回） */
  owner?: string
}

export interface CustomerOrder {
  order_no: string
  item_id: string
  item_title: string
  buyer_id: string
  quantity: number
  amount: string
  status: string
  delivery_method: string
  delivery_fail_reason: string
  card_only_delivered: boolean
  placed_at: string
}

export interface QuickPhrase {
  id: number
  title: string
  content: string
  sort_order: number
}

/** 会话 */
export interface Conversation {
  cid: string
  rawCid: string
  otherUserId: string
  otherUserName: string
  otherUserAvatar: string
  itemTitle: string
  lastMessageSummary: string
  lastMessageTime: number
  unreadCount: number
}

/** 聊天消息 */
export interface ChatMessage {
  messageId: string
  senderId: string
  senderName: string
  isSelf: boolean
  type: 'text' | 'image' | 'system' | 'card'
  text: string
  images: string[]
  time: number
  /** 发送是否失败（仅本地发送的消息可能为 true） */
  failed?: boolean
  /** 发送失败原因（如被安全拦截的明文文案），用于点击感叹号查看 */
  failReason?: string
}

// ==================== 接口方法 ====================

/** 账号列表分页响应 */
export interface ChatAccountsPage {
  data: ChatAccount[]
  total: number
  hasMore: boolean
}

/** 获取账号列表（分页） */
export const getChatAccounts = async (page = 1, pageSize = 20): Promise<ChatAccountsPage> => {
  const res = await get<{ success: boolean; data: ChatAccount[]; total: number; hasMore: boolean }>(
    `${PREFIX}/accounts?page=${page}&page_size=${pageSize}`,
  )
  return { data: res.data || [], total: res.total || 0, hasMore: res.hasMore ?? false }
}

/** 获取当前用户可访问且后端 IM 已连接的账号 ID，用于刷新后自动恢复实时消息订阅 */
export const getConnectedChatAccountIds = async (): Promise<string[]> => {
  const res = await get<{
    success: boolean
    message?: string
    data?: { account_ids: string[] }
  }>(`${PREFIX}/connected-accounts`)
  if (!res.success) throw new Error(res.message || '获取已连接账号失败')
  return res.data?.account_ids || []
}

/** 连接指定账号的IM */
export const connectAccount = (accountId: string) => {
  return post<{ success: boolean; message: string }>(`${PREFIX}/connect/${accountId}`)
}

/** 断开指定账号的IM */
export const disconnectAccount = (accountId: string) => {
  return post<{ success: boolean; message: string }>(`${PREFIX}/disconnect/${accountId}`)
}

/** 获取会话列表 */
export const getConversations = async (
  accountId: string,
  cursor?: number,
  limit: number = 20,
): Promise<{ conversations: Conversation[]; hasMore: boolean; nextCursor: number | null }> => {
  const params = new URLSearchParams()
  if (cursor !== undefined && cursor !== null) params.append('cursor', String(cursor))
  params.append('limit', String(limit))

  const res = await get<{
    success: boolean
    code?: number
    message?: string
    data: { conversations: Conversation[]; hasMore: unknown; nextCursor: unknown } | null
  }>(`${PREFIX}/conversations/${accountId}?${params.toString()}`)
  if (!res.success) throw new ApiBusinessError(res.message || '获取会话列表失败', res.code)
  if (!Array.isArray(res.data?.conversations)) throw new Error('会话列表响应异常，请重试')
  return { conversations: res.data.conversations, ...normalizeHistoryPagination(res.data) }
}

/** 发送文本消息 */
export const sendTextMessage = async (
  accountId: string,
  cid: string,
  toUserId: string,
  text: string,
): Promise<{ success: boolean; message: string; data?: { messageId: string } }> => {
  return post<{ success: boolean; message: string; data?: { messageId: string } }>(`${PREFIX}/send-message/${accountId}`, {
    cid,
    toUserId,
    text,
  })
}

/** 发送图片消息（上传图片文件，后端转存闲鱼CDN后发送） */
export const sendImageMessage = async (
  accountId: string,
  cid: string,
  toUserId: string,
  file: File,
): Promise<{ success: boolean; message: string; data?: { messageId: string; imageUrl: string } }> => {
  const formData = new FormData()
  formData.append('cid', cid)
  formData.append('toUserId', toUserId)
  formData.append('image', file)
  return post<{ success: boolean; message: string; data?: { messageId: string; imageUrl: string } }>(
    `${PREFIX}/send-image/${accountId}`,
    formData,
  )
}

/** 用户信息查询结果 */
export interface UserInfoResult {
  avatar: string
  nick: string
}

/** 批量查询对方用户信息（头像+昵称，需要传会话ID用于调API） */
export const queryUserInfos = async (
  accountId: string,
  queries: { userId: string; cid: string }[],
): Promise<Record<string, UserInfoResult>> => {
  const res = await post<{ success: boolean; code?: number; message?: string; data: Record<string, UserInfoResult> | null }>(
    `${PREFIX}/avatars/${accountId}`,
    { queries },
  )
  if (!res.success) throw new ApiBusinessError(res.message || '查询买家资料失败', res.code)
  if (!res.data || typeof res.data !== 'object' || Array.isArray(res.data)) {
    throw new Error('买家资料响应异常，请重试')
  }
  return res.data
}

export const recallMessage = (
  accountId: string,
  messageId: string,
  messageTime: number,
): Promise<{ success: boolean; message: string }> => {
  return post(`${PREFIX}/recall-message/${accountId}`, { messageId, messageTime })
}

export const getOfficialBlacklistStatus = async (
  accountId: string,
  cid: string,
): Promise<boolean> => {
  const res = await get<{ success: boolean; message?: string; data?: { blocked: boolean } }>(
    `${PREFIX}/official-blacklist/${accountId}/${encodeURIComponent(cid)}`,
  )
  if (!res.success) throw new Error(res.message || '查询黑名单状态失败')
  return !!res.data?.blocked
}

export const changeOfficialBlacklist = async (
  accountId: string,
  cid: string,
  action: 'add' | 'remove',
): Promise<{ success: boolean; message: string; data?: { blocked: boolean } }> => {
  const res = await post<{ success: boolean; message: string; data?: { blocked: boolean } }>(
    `${PREFIX}/official-blacklist/${accountId}/${encodeURIComponent(cid)}/${action}`,
  )
  if (!res.success) throw new Error(res.message || '操作失败')
  return res
}

export const getAccountProfile = async (
  accountId: string,
  cid: string,
): Promise<UserInfoResult> => {
  const res = await get<{ success: boolean; data: UserInfoResult }>(
    `${PREFIX}/account-profile/${accountId}?cid=${encodeURIComponent(cid)}`,
  )
  return res.data || { avatar: '', nick: '' }
}

/** 获取聊天记录 */
export const getMessages = async (
  accountId: string,
  cid: string,
  cursor?: number,
  limit: number = 20,
): Promise<{ messages: ChatMessage[]; hasMore: boolean; nextCursor: number | null }> => {
  const params = new URLSearchParams()
  if (cursor !== undefined && cursor !== null) params.append('cursor', String(cursor))
  params.append('limit', String(limit))

  const res = await get<{
    success: boolean
    code?: number
    message?: string
    data: { messages: ChatMessage[]; hasMore: unknown; nextCursor: unknown } | null
  }>(`${PREFIX}/messages/${accountId}/${cid}?${params.toString()}`)
  if (!res.success) throw new ApiBusinessError(res.message || '获取聊天记录失败', res.code)
  if (!Array.isArray(res.data?.messages)) throw new Error('聊天记录响应异常，请重试')
  return { messages: res.data.messages, ...normalizeHistoryPagination(res.data) }
}

export const getCustomerOrders = async (
  accountId: string,
  buyerId: string,
  chatId?: string,
): Promise<CustomerOrder[]> => {
  const params = new URLSearchParams()
  if (chatId) params.append('chat_id', chatId)
  const res = await get<{ success: boolean; message?: string; data: CustomerOrder[] }>(
    `${PREFIX}/customer-orders/${accountId}/${buyerId}?${params.toString()}`,
  )
  if (!res.success) throw new Error(res.message || '获取客户订单失败')
  return res.data || []
}

export const getQuickPhrases = async (): Promise<QuickPhrase[]> => {
  const res = await get<{ success: boolean; data: QuickPhrase[] }>(`${PREFIX}/quick-phrases`)
  return res.data || []
}

export const createQuickPhrase = async (
  phrase: Omit<QuickPhrase, 'id'>,
): Promise<{ success: boolean; data: QuickPhrase; message: string }> => {
  const res = await post<{ success: boolean; data: QuickPhrase; message: string }>(`${PREFIX}/quick-phrases`, phrase)
  if (!res.success) throw new Error(res.message || '添加快捷短语失败')
  return res
}

export const updateQuickPhrase = async (
  id: number,
  phrase: Omit<QuickPhrase, 'id'>,
): Promise<{ success: boolean; data: QuickPhrase; message: string }> => {
  const res = await put<{ success: boolean; data: QuickPhrase; message: string }>(`${PREFIX}/quick-phrases/${id}`, phrase)
  if (!res.success) throw new Error(res.message || '更新快捷短语失败')
  return res
}

export const deleteQuickPhrase = async (id: number): Promise<{ success: boolean; message: string }> => {
  const res = await del<{ success: boolean; message: string }>(`${PREFIX}/quick-phrases/${id}`)
  if (!res.success) throw new Error(res.message || '删除快捷短语失败')
  return res
}

// ==================== WebSocket 实时推送 ====================

/** WebSocket 推送消息（新消息事件） */
export interface WsPushMessage {
  event: 'new_message' | 'connected' | 'pong'
  cid?: string
  account_id?: string
  message?: ChatMessage
}

/**
 * 获取在线聊天(新) WebSocket 基础地址
 *
 * 使用当前页面同源地址，通过代理转发到backend-web：
 * - 开发环境：Vite proxy (ws:true) 代理到 localhost:8089
 * - 生产环境：Nginx 反代到 backend-web:8089
 */
function getChatNewWsBaseUrl(): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const host = window.location.host
  return `${protocol}//${host}`
}

/**
 * 创建在线聊天(新) WebSocket 连接
 *
 * 连接后会实时接收 IM 推送的新消息
 * 通过查询参数携带登录令牌进行鉴权（浏览器 WebSocket 无法设置请求头）
 */
export function createChatNewWebSocket(accountId: string): WebSocket {
  const wsBase = getChatNewWsBaseUrl()
  const token = localStorage.getItem('auth_token') || ''
  const url = `${wsBase}/api/v1/chat-new/ws/${encodeURIComponent(accountId)}?token=${encodeURIComponent(token)}`
  return new WebSocket(url)
}
