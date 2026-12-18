// 用户相关类型
export type UserRole = 'ADMIN' | 'OPERATOR' | 'MEMBER'

export type UserStatus = 'ACTIVE' | 'INACTIVE' | 'SUSPENDED' | 'DELETED'

export interface User {
  user_id: number
  username: string
  is_admin: boolean
  email?: string
  phone?: string
  role?: UserRole
  status?: UserStatus
  account_limit?: number | null
  balance?: string | null
  expire_at?: string | null
  created_at?: string | null
  last_login_at?: string | null
}

export interface LoginRequest {
  username?: string
  password?: string
  email?: string
  verification_code?: string
  // 极验滑动验证码参数
  geetest_challenge?: string
  geetest_validate?: string
  geetest_seccode?: string
}

export interface LoginResponse {
  success: boolean
  message?: string
  token?: string
  refresh_token?: string
  user_id?: number
  username?: string
  is_admin?: boolean
  account_limit?: number | null
}

// 账号相关类型
export interface Account {
  pk?: number  // 数据库主键
  id: string
  owner_id?: number
  cookie: string
  enabled: boolean
  online?: boolean  // 在线状态：是否已建立真实 WebSocket 连接（口径同仪表盘“在线账号”）
  use_ai_reply: boolean
  use_default_reply: boolean
  auto_confirm: boolean
  scheduled_redelivery?: boolean
  scheduled_rate?: boolean
  auto_polish?: boolean
  confirm_before_send?: boolean
  send_before_confirm?: boolean
  only_send_card?: boolean
  auto_red_flower?: boolean
  ai_reply_block_ordered_users?: boolean
  agree_deliver_enabled?: boolean
  delivery_disabled?: boolean
  delivery_disabled_reason?: string
  auto_close_order?: boolean
  delivery_only_card_after_close?: boolean
  // 禁止发货排除商品列表（命中此列表的 item_id 跳过禁止发货拦截，按正常流程发货）
  delivery_disabled_excluded_item_ids?: string[]
  note?: string
  remark?: string
  pause_duration?: number
  username?: string
  login_password?: string
  show_browser?: boolean
  disable_reason?: string
  created_at?: string
  updated_at?: string
}

export interface AccountDetail extends Account {
  keywords?: Keyword[]
  keywordCount?: number
  aiEnabled?: boolean
  message_expire_time?: number
  reply_delay_seconds?: number
  filter_count?: number  // 消息过滤规则数量
  today_reply_count?: number
  owner_username?: string  // 账号所属用户名（管理员查看全量时展示）
}

// 关键词相关类型
export interface Keyword {
  id?: string
  cookie_id?: string
  account_id?: string  // 查询全部账号时返回
  owner_username?: string | null  // 账号真实所属用户名，缺失时不推测
  keyword: string
  reply: string
  item_id?: string      // 绑定的商品ID，空表示通用关键词
  type?: 'text' | 'image' | 'external_contact' | 'item' | 'normal'  // 关键词类型
  image_url?: string    // 图片类型关键词的图片URL
  location_name?: string
  location_longitude?: string
  location_latitude?: string
  location_title?: string
  location_subtitle?: string
  created_at?: string
  updated_at?: string
}

// 商品相关类型
// 商品规格明细（鱼小铺多规格商品）
export interface ItemSkuSpec {
  name: string   // 规格名，如「颜色」
  value: string  // 规格值，如「红色」
}

export interface ItemSku {
  sku_id: string
  inventory_id?: string
  quantity?: string | number  // 该规格库存
  price?: string              // 该规格价格（元）
  specs?: ItemSkuSpec[]       // 规格名/值组合
}

export interface Item {
  id: string | number
  cookie_id: string
  item_id: string
  title?: string
  item_title?: string
  desc?: string
  item_description?: string
  item_detail?: string
  item_category?: string
  price?: string
  item_price?: string
  item_quantity?: string | number   // 库存（鱼小铺）
  item_shelf_time?: string          // 上架时间（鱼小铺）
  item_status_desc?: string         // 商品状态文案（鱼小铺）
  item_sku_list?: ItemSku[]         // 多规格明细（鱼小铺）
  item_sku_count?: number           // 规格数（鱼小铺）
  is_seller_item?: boolean          // 是否鱼小铺商品（仅鱼小铺可改价）
  has_sku?: boolean
  is_polished?: boolean            // 是否擦亮
  is_multi_spec?: number | boolean
  multi_delivery?: boolean
  multi_quantity_delivery?: number | boolean
  default_reply_enabled?: boolean  // 默认回复是否启用
  has_default_reply?: boolean      // 是否配置了默认回复
  has_card?: boolean               // 是否配置了发货卡券
  ai_prompt?: string               // AI提示词
  has_ai_prompt?: boolean          // 是否配置了AI提示词
  created_at?: string
  updated_at?: string
}

// 订单相关类型
export interface Order {
  id: string
  order_id: string
  cookie_id: string
  item_id: string
  item_title?: string  // 商品标题
  buyer_id: string
  buyer_fish_nick?: string  // 买家闲鱼昵称（明文）
  chat_id?: string  // 聊天会话ID
  sku_info?: string
  quantity: number
  amount: string
  status: OrderStatus
  is_bargain?: boolean  // 是否小刀
  is_rated?: boolean  // 是否已评价
  is_red_flower?: boolean  // 是否已求小红花
  is_unregistered?: boolean  // 是否已请求注销接口
  unregister_error_reason?: string  // 注销接口错误原因
  // 收货人信息
  receiver_name?: string  // 收货人姓名
  receiver_phone?: string  // 收货人手机号
  receiver_address?: string  // 收货地址
  // 发货信息
  delivery_method?: 'manual' | 'auto' | 'scheduled'  // 发货方式：manual-手动发货, auto-自动发货, scheduled-定时发货
  delivery_content?: string  // 发货内容（卡券内容）
  delivery_fail_reason?: string  // 发货失败原因
  card_only_delivered?: boolean  // 只发卡券流程已处理，禁止重复耗卡
  delivery_send_status?: 'success' | 'failed' | 'unknown' | 'timeout' | null  // 关联消息日志：发送状态
  delivery_send_fail_reason?: string | null  // 关联消息日志：发送失败原因
  is_agent_order?: boolean  // 是否是代销订单
  source?: string  // 数据来源
  placed_at?: string  // 订单时间（下单时间）
  created_at?: string
  updated_at?: string
}

export type OrderStatus = 
  | 'pending_payment'
  | 'processing' 
  | 'processed' 
  | 'pending_ship'
  | 'shipped' 
  | 'completed' 
  | 'refunding'
  | 'refunded'
  | 'cancelled' 
  | 'unknown'

// 通知渠道相关类型
export interface NotificationChannel {
  id: string
  cookie_id?: string
  name: string
  type: 'dingtalk' | 'feishu' | 'bark' | 'email' | 'webhook' | 'wechat' | 'telegram' | 'pushplus'
  channel_type?: string
  channel_name?: string
  channel_config?: string
  config?: Record<string, unknown>
  config_error?: string
  raw_config?: string
  enabled: boolean
  created_at?: string
  updated_at?: string
}

// 消息通知相关类型 - 匹配后端接口
// 后端返回格式: { cookie_id: [ { id, channel_id, enabled, channel_name, ... } ] }
export type NotifyType = 'chat' | 'delivery' | 'account' | 'monitor'

export interface MessageNotification {
  id: number
  cookie_id: string
  channel_id: number
  channel_name?: string
  /** 绑定本身是否启用，与渠道总开关分开。 */
  subscription_enabled?: boolean
  /** 所属渠道是否启用。 */
  channel_enabled?: boolean
  enabled: boolean
  /** 订阅哪几类通知，缺省视为全开 */
  notify_types?: NotifyType[]
}

// 系统设置相关类型
export interface DisclaimerSettings {
  'disclaimer.title': string
  'disclaimer.content': string
  'disclaimer.checkbox_text': string
  'disclaimer.agree_button_text': string
  'disclaimer.disagree_button_text': string
}

export interface LoginBrandingSettings {
  'login.system_name': string
  'login.system_title': string
  'login.system_description': string
}

export interface AuthFooterAdSettings {
  'auth.footer_ad_html': string
}

export type ThemeEffect = 'solid' | 'gradient'
export type ThemeColorPreset = 'ocean' | 'emerald' | 'violet' | 'indigo' | 'amber' | 'sunset' | 'aurora' | 'rose' | 'ruby'
export type ThemeFontFamily = 'system' | 'yahei' | 'heiti' | 'songti' | 'kaiti' | 'fangsong' | 'xingkai' | 'rounded' | 'monospace'

export interface ThemeAppearanceSettings {
  'theme.effect': ThemeEffect
  'theme.color_preset': ThemeColorPreset
}

export interface ThemeFontSettings {
  'theme.font_family': ThemeFontFamily
}

export type ThemeSettings = ThemeAppearanceSettings & ThemeFontSettings
export type PasswordLoginMode = 'protocol' | 'browser'
export type SliderMode = 'browser' | 'real_mouse'
export type TokenApiMode = 'web' | 'remote'
export type PaymentChannel = 'alipay' | 'zzcode'
export type ZzcodePayType = 'alipay' | 'wxpay' | 'qqpay'

export interface SystemSettings {
  ai_model?: string
  ai_api_key?: string
  ai_api_url?: string
  ai_base_url?: string
  'runtime.is_exe_mode'?: boolean
  default_reply?: string
  registration_enabled?: boolean
  'user.recharge_registration_enabled'?: boolean
  'user.recharge_registration_amount'?: string
  show_default_login_info?: boolean
  login_captcha_enabled?: boolean
  'disclaimer.title'?: string
  'disclaimer.content'?: string
  'disclaimer.checkbox_text'?: string
  'disclaimer.agree_button_text'?: string
  'disclaimer.disagree_button_text'?: string
  'login.system_name'?: string
  'login.system_title'?: string
  'login.system_description'?: string
  'auth.footer_ad_html'?: string
  'theme.effect'?: ThemeEffect
  'theme.color_preset'?: ThemeColorPreset
  'theme.font_family'?: ThemeFontFamily
  // SMTP邮件配置
  smtp_server?: string
  smtp_port?: number | string
  smtp_user?: string
  smtp_password?: string
  smtp_from?: string
  'auth.email_allowed_suffixes'?: string
  'auth.email_denied_suffixes'?: string
  'auth.email_denied_message'?: string
  smtp_use_tls?: boolean
  smtp_use_ssl?: boolean
  // 模块设置
  'distribution.fee_type'?: string  // fixed-固定金额, percent-百分比
  'distribution.fee_rate'?: string
  'distribution.pickup_link_enabled'?: boolean
  // 支付宝配置
  'alipay.app_id'?: string
  'alipay.private_key'?: string
  'alipay.alipay_public_key'?: string
  'alipay.gateway_url'?: string
  'alipay.notify_url'?: string
  // 支付渠道与码支付配置
  'payment.channel'?: PaymentChannel
  'zzcode.pid'?: string
  'zzcode.key'?: string
  'zzcode.gateway'?: string
  'zzcode.notify_url'?: string
  'zzcode.return_url'?: string
  'zzcode.pay_types'?: string
  // 提现配置
  'withdraw.disabled'?: boolean
  'withdraw.notify_email'?: string
  'withdraw.min_amount'?: string
  'withdraw.fee_rate'?: string
  // 日志配置
  'log.retention_days'?: string
  // 账号安全设置
  'account.face_verify_timeout_disable'?: boolean
  // 账号密码登录方式
  'password_login.mode'?: PasswordLoginMode
  'password_login.remote_url'?: string
  'password_login.remote_secret_key'?: string
  'captcha.slider_mode'?: SliderMode
  // Token获取方式
  'token.api_mode'?: TokenApiMode
  'token.remote_url'?: string
  'token.remote_secret_key'?: string
  // 代理设置
  'proxy.api_url'?: string
  'proxy.enabled'?: boolean
  // 用户到期/续期设置
  'user.renew_month_price'?: string
  'user.register_default_days'?: string
  [key: string]: unknown
}

// API 响应类型
export interface ApiResponse<T = unknown> {
  success: boolean
  code?: number
  message?: string
  data?: T
  // 后端兼容字段
  msg?: string
  detail?: string
}

// 仪表盘统计类型
export interface DashboardStats {
  totalAccounts: number
  totalKeywords: number
  activeAccounts: number
  totalOrders: number
}

// 消息过滤规则类型
export type MessageFilterType = 'skip_reply' | 'skip_notify'

export interface MessageFilter {
  id: number
  account_id: string
  keyword: string
  filter_type: MessageFilterType
  enabled: boolean
  created_at?: string
  updated_at?: string
}

export interface MessageFilterCreate {
  account_id: string
  keyword: string
  filter_types: MessageFilterType[]
}

export interface MessageFilterBatchCreate {
  account_ids: string[]
  keyword: string
  filter_types: MessageFilterType[]
}

export interface MessageFilterUpdate {
  keyword?: string
  filter_type?: MessageFilterType
  enabled?: boolean
}
