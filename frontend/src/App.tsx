import React, { Suspense, useEffect, useState } from 'react'
import { BrowserRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { useAuthStore } from '@/store/authStore'
import { useLogout } from '@/utils/useLogout'
import { Loading } from '@/components/common/Loading'
import { MainLayout } from '@/components/layout/MainLayout'
import { Toast } from '@/components/common/Toast'
import { DisclaimerModal } from '@/components/common/DisclaimerModal'
import { verifyToken } from '@/api/auth'
import { getHiddenMenuKeysFromSettings, getPublicSystemSettings, getSystemSettings, getUserSetting, normalizeDisclaimerSettings, updateUserSetting } from '@/api/settings'
import { getMenuAccessFallbackPath, isPathBlockedForUser } from '@/config/navigation'
import { useMenuVisibilityStore } from '@/store/menuVisibilityStore'
import { applyThemeSettings, initializeThemeMode } from '@/utils/theme'
import type { DisclaimerSettings } from '@/types'

// 登录/注册/激活码页面保持同步导入（首屏必需）
import { Login } from '@/pages/auth/Login'
import { Register } from '@/pages/auth/Register'
import { ForgotPassword } from '@/pages/auth/ForgotPassword'
import { GetActivation } from '@/pages/auth/GetActivation'
import { RenewActivation } from '@/pages/auth/RenewActivation'
import { GetLocalVersion } from '@/pages/auth/GetLocalVersion'
import { GetSourceCode } from '@/pages/auth/GetSourceCode'

// 页面组件懒加载，按需加载提升首屏速度
const Dashboard = React.lazy(() => import('@/pages/dashboard/Dashboard').then(m => ({ default: m.Dashboard })))
const Home = React.lazy(() => import('@/pages/home/Home').then(m => ({ default: m.Home })))
const SelfUnblock = React.lazy(() => import('@/pages/home/SelfUnblock').then(m => ({ default: m.SelfUnblock })))
const OnlineInstall = React.lazy(() => import('@/pages/online-install/OnlineInstall').then(m => ({ default: m.OnlineInstall })))
const DataOverview = React.lazy(() => import('@/pages/data_analysis/DataOverview').then(m => ({ default: m.DataOverview })))
const Accounts = React.lazy(() => import('@/pages/accounts/Accounts').then(m => ({ default: m.Accounts })))
const Items = React.lazy(() => import('@/pages/items/Items').then(m => ({ default: m.Items })))
const Orders = React.lazy(() => import('@/pages/orders/Orders').then(m => ({ default: m.Orders })))
const Keywords = React.lazy(() => import('@/pages/keywords/Keywords').then(m => ({ default: m.Keywords })))
const About = React.lazy(() => import('@/pages/about/About').then(m => ({ default: m.About })))
const PublicAbout = React.lazy(() => import('@/pages/about/PublicAbout').then(m => ({ default: m.PublicAbout })))
const Disclaimer = React.lazy(() => import('@/pages/disclaimer/Disclaimer').then(m => ({ default: m.Disclaimer })))
const NotificationChannels = React.lazy(() => import('@/pages/notifications/NotificationChannels').then(m => ({ default: m.NotificationChannels })))
const MessageNotifications = React.lazy(() => import('@/pages/notifications/MessageNotifications').then(m => ({ default: m.MessageNotifications })))
const Settings = React.lazy(() => import('@/pages/settings/Settings').then(m => ({ default: m.Settings })))
const MessageFilters = React.lazy(() => import('@/pages/messageFilters/MessageFilters').then(m => ({ default: m.MessageFilters })))
const Feedback = React.lazy(() => import('@/pages/feedback/Feedback'))
const Announcements = React.lazy(() => import('@/pages/announcements/Announcements').then(m => ({ default: m.Announcements })))
const PopupAnnouncements = React.lazy(() => import('@/pages/announcements/PopupAnnouncements').then(m => ({ default: m.PopupAnnouncements })))
const SiteMessages = React.lazy(() => import('@/pages/site_messages/SiteMessages').then(m => ({ default: m.SiteMessages })))
const AdManage = React.lazy(() => import('@/pages/advertisements/AdManage'))
const AdApply = React.lazy(() => import('@/pages/advertisements/AdApply'))
const Tutorial = React.lazy(() => import('@/pages/tutorial/Tutorial').then(m => ({ default: m.Tutorial })))
const ItemSearch = React.lazy(() => import('@/pages/search/ItemSearch').then(m => ({ default: m.ItemSearch })))
const GoofishCompass = React.lazy(() => import('@/pages/compass/GoofishCompass').then(m => ({ default: m.GoofishCompass })))
const GoofishScheduledCrawler = React.lazy(() => import('@/pages/crawler/GoofishScheduledCrawler').then(m => ({ default: m.GoofishScheduledCrawler })))
const Cards = React.lazy(() => import('@/pages/cards/Cards').then(m => ({ default: m.Cards })))
const PersonalSettings = React.lazy(() => import('@/pages/personalSettings/PersonalSettings').then(m => ({ default: m.PersonalSettings })))
const Blacklist = React.lazy(() => import('@/pages/blacklist/Blacklist'))
const SupplyManagement = React.lazy(() => import('@/pages/distribution/SupplyManagement').then(m => ({ default: m.SupplyManagement })))
const DockedProducts = React.lazy(() => import('@/pages/distribution/DockedProducts').then(m => ({ default: m.DockedProducts })))
const DealerManagement = React.lazy(() => import('@/pages/distribution/DealerManagement').then(m => ({ default: m.DealerManagement })))
const FundFlows = React.lazy(() => import('@/pages/distribution/FundFlows').then(m => ({ default: m.FundFlows })))
const SubDealerManagement = React.lazy(() => import('@/pages/distribution/SubDealerManagement').then(m => ({ default: m.SubDealerManagement })))
const SourceManagement = React.lazy(() => import('@/pages/distribution/SourceManagement').then(m => ({ default: m.SourceManagement })))
const AgentOrders = React.lazy(() => import('@/pages/distribution/AgentOrders').then(m => ({ default: m.AgentOrders })))
const CardPickup = React.lazy(() => import('@/pages/distribution/CardPickup').then(m => ({ default: m.CardPickup })))

// 共享多人扫码登录
const SharedScanManager = React.lazy(() => import('@/pages/shared-scan/SharedScanManager').then(m => ({ default: m.SharedScanManager })))
const SharedScanPage = React.lazy(() => import('@/pages/shared-scan/SharedScanPage').then(m => ({ default: m.SharedScanPage })))

// 同意后发货 - 买家提货页（无需登录，公开访问）
const AgreePickupPage = React.lazy(() => import('@/pages/agree-pickup/AgreePickupPage').then(m => ({ default: m.AgreePickupPage })))

// 商品发布页面懒加载
const ProductMaterials = React.lazy(() => import('@/pages/product-publish/ProductMaterials').then(m => ({ default: m.ProductMaterials })))
const ProductPublish = React.lazy(() => import('@/pages/product-publish/ProductPublish').then(m => ({ default: m.ProductPublish })))
const BatchPublish = React.lazy(() => import('@/pages/product-publish/BatchPublish').then(m => ({ default: m.BatchPublish })))
const ScheduledPublishRules = React.lazy(() => import('@/pages/product-publish/ScheduledPublishRules').then(m => ({ default: m.ScheduledPublishRules })))
const PublishAddresses = React.lazy(() => import('@/pages/product-publish/PublishAddresses').then(m => ({ default: m.PublishAddresses })))
const PublishLogs = React.lazy(() => import('@/pages/product-publish/PublishLogs').then(m => ({ default: m.PublishLogs })))
const ListingMonitor = React.lazy(() => import('@/pages/product-monitor/ListingMonitor').then(m => ({ default: m.ListingMonitor })))
const MonitorOverview = React.lazy(() => import('@/pages/product-monitor/MonitorOverview').then(m => ({ default: m.MonitorOverview })))
const MonitorCategory = React.lazy(() => import('@/pages/product-monitor/MonitorCategory').then(m => ({ default: m.MonitorCategory })))
const MonitorLogs = React.lazy(() => import('@/pages/product-monitor/MonitorLogs').then(m => ({ default: m.MonitorLogs })))
const MonitorItems = React.lazy(() => import('@/pages/product-monitor/MonitorItems').then(m => ({ default: m.MonitorItems })))
const OrderFallbackAccount = React.lazy(() => import('@/pages/product-monitor/OrderFallbackAccount').then(m => ({ default: m.OrderFallbackAccount })))
const CollectFallbackAccount = React.lazy(() => import('@/pages/product-monitor/CollectFallbackAccount').then(m => ({ default: m.CollectFallbackAccount })))

// 管理员页面懒加载
const Users = React.lazy(() => import('@/pages/admin/Users').then(m => ({ default: m.Users })))
const PaymentOrders = React.lazy(() => import('@/pages/admin/PaymentOrders').then(m => ({ default: m.PaymentOrders })))
const Logs = React.lazy(() => import('@/pages/admin/Logs').then(m => ({ default: m.Logs })))
const AutoReplyLogs = React.lazy(() => import('@/pages/autoReplyLogs/AutoReplyLogs').then(m => ({ default: m.AutoReplyLogs })))
const RiskLogs = React.lazy(() => import('@/pages/admin/RiskLogs').then(m => ({ default: m.RiskLogs })))
const AccountLoginLogs = React.lazy(() => import('@/pages/admin/AccountLoginLogs').then(m => ({ default: m.AccountLoginLogs })))
const UserLoginLogs = React.lazy(() => import('@/pages/admin/UserLoginLogs').then(m => ({ default: m.UserLoginLogs })))
const RegistrationLogs = React.lazy(() => import('@/pages/admin/RegistrationLogs').then(m => ({ default: m.RegistrationLogs })))
const SecurityLogs = React.lazy(() => import('@/pages/admin/SecurityLogs').then(m => ({ default: m.SecurityLogs })))
const EmailLogs = React.lazy(() => import('@/pages/admin/EmailLogs').then(m => ({ default: m.EmailLogs })))
const DbBackupLogs = React.lazy(() => import('@/pages/admin/DbBackupLogs').then(m => ({ default: m.DbBackupLogs })))
const DataManagement = React.lazy(() => import('@/pages/admin/DataManagement').then(m => ({ default: m.DataManagement })))
const ScheduledTasks = React.lazy(() => import('@/pages/admin/ScheduledTasks').then(m => ({ default: m.ScheduledTasks })))
const RedeliveryBatches = React.lazy(() => import('@/pages/redeliveryLogs/RedeliveryBatches').then(m => ({ default: m.RedeliveryBatches })))
const RedeliveryBatchDetailPage = React.lazy(() => import('@/pages/redeliveryLogs/RedeliveryBatchDetail').then(m => ({ default: m.RedeliveryBatchDetailPage })))
const RateBatches = React.lazy(() => import('@/pages/rateLogs/RateBatches').then(m => ({ default: m.RateBatches })))
const RateBatchDetailPage = React.lazy(() => import('@/pages/rateLogs/RateBatchDetail').then(m => ({ default: m.RateBatchDetailPage })))
const PolishBatches = React.lazy(() => import('@/pages/polishLogs/PolishBatches').then(m => ({ default: m.PolishBatches })))
const PolishBatchDetailPage = React.lazy(() => import('@/pages/polishLogs/PolishBatchDetail').then(m => ({ default: m.PolishBatchDetailPage })))
const LoginRenewBatches = React.lazy(() => import('@/pages/loginRenewLogs/LoginRenewBatches').then(m => ({ default: m.LoginRenewBatches })))
const LoginRenewBatchDetailPage = React.lazy(() => import('@/pages/loginRenewLogs/LoginRenewBatchDetail').then(m => ({ default: m.LoginRenewBatchDetailPage })))
const TokenRenewalBatches = React.lazy(() => import('@/pages/tokenRenewalLogs/TokenRenewalBatches').then(m => ({ default: m.TokenRenewalBatches })))
const TokenRenewalBatchDetailPage = React.lazy(() => import('@/pages/tokenRenewalLogs/TokenRenewalBatchDetail').then(m => ({ default: m.TokenRenewalBatchDetailPage })))
const CookiesRefreshBatches = React.lazy(() => import('@/pages/cookiesRefreshLogs/CookiesRefreshBatches').then(m => ({ default: m.CookiesRefreshBatches })))
const CookiesRefreshBatchDetailPage = React.lazy(() => import('@/pages/cookiesRefreshLogs/CookiesRefreshBatchDetail').then(m => ({ default: m.CookiesRefreshBatchDetailPage })))
const ApiCookieRenewBatches = React.lazy(() => import('@/pages/apiCookieRenewLogs/ApiCookieRenewBatches').then(m => ({ default: m.ApiCookieRenewBatches })))
const ApiCookieRenewBatchDetailPage = React.lazy(() => import('@/pages/apiCookieRenewLogs/ApiCookieRenewBatchDetail').then(m => ({ default: m.ApiCookieRenewBatchDetailPage })))
const CloseNoticeBatches = React.lazy(() => import('@/pages/closeNoticeLogs/CloseNoticeBatches').then(m => ({ default: m.CloseNoticeBatches })))
const CloseNoticeBatchDetailPage = React.lazy(() => import('@/pages/closeNoticeLogs/CloseNoticeBatchDetail').then(m => ({ default: m.CloseNoticeBatchDetailPage })))
const RedFlowerBatches = React.lazy(() => import('@/pages/redFlowerLogs/RedFlowerBatches').then(m => ({ default: m.RedFlowerBatches })))
const RedFlowerBatchDetailPage = React.lazy(() => import('@/pages/redFlowerLogs/RedFlowerBatchDetail').then(m => ({ default: m.RedFlowerBatchDetailPage })))

// 懒加载页面的加载遮罩
function PageLoading() {
  return (
    <div className="flex items-center justify-center h-full min-h-[200px]">
      <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-500"></div>
    </div>
  )
}

// 免责声明同意状态的 key
const DISCLAIMER_AGREED_KEY = 'disclaimer_agreed'

// Protected route wrapper
function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { user, isAuthenticated, setAuth, clearAuth, token: storeToken, _hasHydrated,
    authRevision, isLoggingOut } = useAuthStore()
  const { loggingOut: disclaimerLoggingOut, handleLogout } = useLogout()
  const { hiddenMenuKeys, isExeMode, isDistributionEnabled, setHiddenMenuKeys, setIsExeMode, setIsDistributionEnabled } = useMenuVisibilityStore()
  const location = useLocation()
  const [authState, setAuthState] = useState<'checking' | 'authenticated' | 'unauthenticated'>('checking')
  const [disclaimerState, setDisclaimerState] = useState<'checking' | 'agreed' | 'pending'>('checking')
  const [menuState, setMenuState] = useState<'checking' | 'ready'>('checking')
  const [showDisclaimer, setShowDisclaimer] = useState(false)
  const [disclaimerSettings, setDisclaimerSettings] = useState<DisclaimerSettings>(() => normalizeDisclaimerSettings())

  useEffect(() => {
    // 等待 zustand persist 完成 hydration
    if (!_hasHydrated || isLoggingOut) {
      return
    }
    // 身份变化或卸载后忽略旧检查，避免全局布尔锁跳过新会话的验证。
    let active = true
    const isCurrent = () => {
      const current = useAuthStore.getState()
      return active && current.authRevision === authRevision && !current.isLoggingOut
        && (!current.token || localStorage.getItem('auth_token') === current.token)
    }
    
    const checkAuth = async () => {
      // 优先使用 store 中的 token，其次是 localStorage
      const token = storeToken || localStorage.getItem('auth_token')
      
      if (!token) {
        setAuthState('unauthenticated')
        setMenuState('ready')
        return
      }

      // 验证 token 有效性（不再单纯相信本地 isAuthenticated 状态）
      try {
        const result = await verifyToken()
        const currentAuth = useAuthStore.getState()
        if (!isCurrent()) return
        if (result.authenticated && result.user_id) {
          const refreshToken = localStorage.getItem('refresh_token') || ''
          const accepted = setAuth(currentAuth.token || token, refreshToken, {
            user_id: result.user_id,
            username: result.username || '',
            is_admin: result.is_admin || false,
            account_limit: result.account_limit,
          }, authRevision)
          if (!accepted) return
          setAuthState('authenticated')
          
          // 检查免责声明同意状态
          try {
            const settingResult = await getUserSetting(DISCLAIMER_AGREED_KEY)
            if (!isCurrent()) return
            if (settingResult.success && settingResult.value === 'true') {
              setDisclaimerState('agreed')
            } else {
              setDisclaimerState('pending')
              setShowDisclaimer(true)
            }
          } catch {
            if (!isCurrent()) return
            // 设置不存在，需要显示免责声明
            setDisclaimerState('pending')
            setShowDisclaimer(true)
          }

          try {
            const settingsResult = await getSystemSettings()
            if (!isCurrent()) return
            if (settingsResult.success && settingsResult.data) {
              applyThemeSettings(settingsResult.data)
              setDisclaimerSettings(normalizeDisclaimerSettings(settingsResult.data))
              setIsExeMode(Boolean(settingsResult.data['runtime.is_exe_mode']))
              setHiddenMenuKeys(getHiddenMenuKeysFromSettings(settingsResult.data))
              setIsDistributionEnabled(settingsResult.data['distribution.enabled'] === true)
            } else {
              setDisclaimerSettings(normalizeDisclaimerSettings())
              setIsExeMode(false)
              setHiddenMenuKeys([])
              setIsDistributionEnabled(false)
            }
          } catch {
            if (!isCurrent()) return
            setDisclaimerSettings(normalizeDisclaimerSettings())
            setIsExeMode(false)
            setHiddenMenuKeys([])
            setIsDistributionEnabled(false)
          } finally {
            if (isCurrent()) setMenuState('ready')
          }
        } else {
          clearAuth()
          setAuthState('unauthenticated')
          setMenuState('ready')
        }
      } catch {
        if (isCurrent()) {
          clearAuth()
          setAuthState('unauthenticated')
          setMenuState('ready')
        }
      }
    }

    void checkAuth()
    return () => { active = false }
  }, [_hasHydrated, isAuthenticated, storeToken, authRevision, isLoggingOut,
    setAuth, clearAuth, setHiddenMenuKeys, setIsExeMode, setIsDistributionEnabled])

  // 同意免责声明
  const handleAgreeDisclaimer = async () => {
    try {
      await updateUserSetting(DISCLAIMER_AGREED_KEY, 'true', '用户已同意免责声明')
      setDisclaimerState('agreed')
      setShowDisclaimer(false)
    } catch {
      // 保存失败也允许继续使用
      setDisclaimerState('agreed')
      setShowDisclaimer(false)
    }
  }

  // 等待 hydration 或检查完成
  if (!_hasHydrated || authState === 'checking' || menuState === 'checking') {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-50 dark:bg-slate-900">
        <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-500"></div>
      </div>
    )
  }

  if (authState === 'unauthenticated' || !isAuthenticated || !storeToken) {
    return <Navigate to="/login" replace />
  }

  // 未同意免责声明时显示弹窗，阻止使用系统
  if (disclaimerState === 'pending' || showDisclaimer) {
    return (
      <>
        <DisclaimerModal
          isOpen={showDisclaimer}
          settings={disclaimerSettings}
          onAgree={handleAgreeDisclaimer}
          onDisagree={handleLogout}
          busy={disclaimerLoggingOut}
        />
        {disclaimerLoggingOut && <div className="fixed inset-0 z-[250]">
          <Loading fullScreen text="正在退出登录..." />
        </div>}
        <div className="min-h-screen bg-slate-50 dark:bg-slate-900" />
      </>
    )
  }

  // 还在检查免责声明状态
  if (disclaimerState === 'checking') {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-50 dark:bg-slate-900">
        <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-500"></div>
      </div>
    )
  }

  if (isPathBlockedForUser(location.pathname, hiddenMenuKeys, Boolean(user?.is_admin), isExeMode, isDistributionEnabled)) {
    if (location.pathname.startsWith('/distribution/')) {
      return <div className="flex min-h-[55vh] items-center justify-center p-6"><div role="status" className="vben-card max-w-lg text-center"><h1 className="text-lg font-semibold text-slate-900 dark:text-white">分销功能已关闭</h1><p className="mt-2 text-sm text-slate-600 dark:text-slate-300">管理员关闭了分销功能，分销管理数据和操作目前不可用。</p></div></div>
    }
    return <Navigate to={getMenuAccessFallbackPath(hiddenMenuKeys, Boolean(user?.is_admin), isExeMode)} replace />
  }

  return <>{children}</>
}

function App() {
  const { setIsExeMode } = useMenuVisibilityStore()

  useEffect(() => {
    let cancelled = false

    initializeThemeMode()
    applyThemeSettings()

    const bootstrapTheme = async () => {
      try {
        const result = await getPublicSystemSettings()
        if (!cancelled && result.success) {
          applyThemeSettings(result.data)
          setIsExeMode(Boolean(result.data?.['runtime.is_exe_mode']))
        }
      } catch {
        if (!cancelled) {
          applyThemeSettings()
          setIsExeMode(false)
        }
      }
    }

    bootstrapTheme()

    return () => {
      cancelled = true
    }
  }, [setIsExeMode])

  return (
    <BrowserRouter>
      <Toast />
      <Suspense fallback={<PageLoading />}>
        <Routes>
          {/* Public routes */}
          <Route path="/" element={<Home />} />
          <Route path="/self-unblock" element={<SelfUnblock />} />
          <Route path="/online-install" element={<OnlineInstall />} />
          <Route path="/login" element={<Login />} />
          <Route path="/register" element={<Register />} />
          <Route path="/forgot-password" element={<ForgotPassword />} />
          <Route path="/get-activation" element={<GetActivation />} />
          <Route path="/renew-activation" element={<RenewActivation />} />
          <Route path="/get-local-version" element={<GetLocalVersion />} />
          <Route path="/get-source-code" element={<GetSourceCode />} />
          <Route path="/about-public" element={<PublicAbout />} />
          {/* 兼职端扫码页面：无需登录，公开访问 */}
          <Route path="/shared-scan-page" element={<SharedScanPage />} />
          {/* 同意后发货提货页：无需登录，公开访问 */}
          <Route path="/agree-pickup" element={<AgreePickupPage />} />

          {/* Protected routes */}
          <Route
            element={
              <ProtectedRoute>
                <MainLayout />
              </ProtectedRoute>
            }
          >
            <Route path="dashboard" element={<Dashboard />} />
            <Route path="data-analysis/overview" element={<DataOverview />} />
            <Route path="accounts" element={<Accounts />} />
            <Route path="accounts/shared-scan" element={<SharedScanManager />} />
            <Route path="items" element={<Items />} />
            <Route path="orders" element={<Orders />} />
            <Route path="keywords" element={<Keywords />} />
            <Route path="message-logs" element={<AutoReplyLogs />} />
            <Route path="account-login-logs" element={<Navigate to="/admin/account-login-logs" replace />} />
            <Route path="risk-logs" element={<RiskLogs />} />
            <Route path="message-filters" element={<MessageFilters />} />
            {/* 在线聊天由 MainLayout 直接渲染以实现 KeepAlive，此处仅保留路由占位 */}
            <Route path="online-chat-new" element={<></>} />
            <Route path="notification-channels" element={<NotificationChannels />} />
            <Route path="message-notifications" element={<MessageNotifications />} />
            <Route path="feedback" element={<Feedback />} />
            <Route path="ad-apply" element={<AdApply />} />
            <Route path="item-search" element={<ItemSearch />} />
            <Route path="goofish-compass" element={<GoofishCompass />} />
            <Route path="goofish-scheduled-crawler" element={<GoofishScheduledCrawler />} />
            <Route path="cards" element={<Cards />} />
            <Route path="distribution/supply" element={<SupplyManagement />} />
            <Route path="distribution/card-pickup" element={<CardPickup />} />
            <Route path="distribution/docked" element={<DockedProducts />} />
            <Route path="distribution/dealers" element={<DealerManagement />} />
            <Route path="distribution/sub-dealers" element={<SubDealerManagement />} />
            <Route path="admin/fund-flows" element={<FundFlows />} />
            <Route path="distribution/sources" element={<SourceManagement />} />
            <Route path="distribution/agent-orders" element={<AgentOrders />} />
            {/* 商品发布 */}
            <Route path="product-publish/materials" element={<ProductMaterials />} />
            <Route path="product-publish/single" element={<ProductPublish />} />
            <Route path="product-publish/batch" element={<BatchPublish />} />
            <Route path="product-publish/scheduled" element={<ScheduledPublishRules />} />
            <Route path="product-publish/addresses" element={<PublishAddresses />} />
            <Route path="product-publish/logs" element={<PublishLogs />} />
            {/* 商品监控 */}
            <Route path="product-monitor/overview" element={<MonitorOverview />} />
            <Route path="product-monitor/categories" element={<MonitorCategory />} />
            <Route path="product-monitor/listing" element={<ListingMonitor />} />
            <Route path="product-monitor/logs" element={<MonitorLogs />} />
            <Route path="product-monitor/items" element={<MonitorItems />} />
            <Route path="product-monitor/order-fallback-accounts" element={<OrderFallbackAccount />} />
            <Route path="product-monitor/collect-fallback-accounts" element={<CollectFallbackAccount />} />
            <Route path="personal-settings" element={<PersonalSettings />} />
            <Route path="blacklist" element={<Blacklist />} />
            <Route path="settings" element={<Settings />} />
            {/* 共享多人扫码登录管理端 */}
            <Route path="shared-scan" element={<Navigate to="/accounts/shared-scan" replace />} />
            <Route path="disclaimer" element={<Disclaimer />} />
            <Route path="about" element={<About />} />
            <Route path="tutorial" element={<Tutorial />} />

            {/* Admin routes */}
            <Route path="admin/users" element={<Users />} />
            <Route path="admin/payment-orders" element={<PaymentOrders />} />
            <Route path="admin/logs" element={<Logs />} />
            <Route path="admin/account-login-logs" element={<AccountLoginLogs />} />
            <Route path="admin/user-login-logs" element={<UserLoginLogs />} />
            <Route path="admin/registration-logs" element={<RegistrationLogs />} />
            <Route path="admin/security-logs" element={<SecurityLogs />} />
            <Route path="admin/email-logs" element={<EmailLogs />} />
            <Route path="admin/db-backup-logs" element={<DbBackupLogs />} />
            <Route path="admin/auto-reply-logs" element={<Navigate to="/message-logs" replace />} />
            <Route path="admin/risk-logs" element={<Navigate to="/risk-logs" replace />} />
            <Route path="admin/data" element={<DataManagement />} />
            <Route path="admin/redelivery-batches" element={<RedeliveryBatches />} />
            <Route path="admin/redelivery-batches/:batchId" element={<RedeliveryBatchDetailPage />} />
            <Route path="admin/rate-batches" element={<RateBatches />} />
            <Route path="admin/rate-batches/:batchId" element={<RateBatchDetailPage />} />
            <Route path="admin/polish-batches" element={<PolishBatches />} />
            <Route path="admin/polish-batches/:batchId" element={<PolishBatchDetailPage />} />
            <Route path="admin/login-renew-batches" element={<LoginRenewBatches />} />
            <Route path="admin/login-renew-batches/:batchId" element={<LoginRenewBatchDetailPage />} />
            <Route path="admin/token-renewal-batches" element={<TokenRenewalBatches />} />
            <Route path="admin/token-renewal-batches/:batchId" element={<TokenRenewalBatchDetailPage />} />
            <Route path="admin/cookies-refresh-batches" element={<CookiesRefreshBatches />} />
            <Route path="admin/cookies-refresh-batches/:batchId" element={<CookiesRefreshBatchDetailPage />} />
            <Route path="admin/api-cookie-renew-batches" element={<ApiCookieRenewBatches />} />
            <Route path="admin/api-cookie-renew-batches/:batchId" element={<ApiCookieRenewBatchDetailPage />} />
            <Route path="admin/close-notice-batches" element={<CloseNoticeBatches />} />
            <Route path="admin/close-notice-batches/:batchId" element={<CloseNoticeBatchDetailPage />} />
            <Route path="admin/red-flower-batches" element={<RedFlowerBatches />} />
            <Route path="admin/red-flower-batches/:batchId" element={<RedFlowerBatchDetailPage />} />
            <Route path="admin/scheduled-tasks" element={<ScheduledTasks />} />
            <Route path="admin/announcements" element={<Announcements />} />
            <Route path="admin/ad-manage" element={<AdManage />} />
            <Route path="admin/popup-announcements" element={<PopupAnnouncements />} />
            <Route path="admin/site-messages" element={<SiteMessages />} />
          </Route>

          {/* Catch all */}
          <Route path="*" element={<Navigate to="/dashboard" replace />} />
        </Routes>
      </Suspense>
    </BrowserRouter>
  )
}

export default App
