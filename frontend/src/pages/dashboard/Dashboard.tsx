/** 仪表盘展示当前用户统计与独立加载的订单趋势。 */
import { useEffect } from 'react'
import { motion } from 'framer-motion'
import { Activity, Calendar, MessageSquare, RefreshCw, Shield, ShoppingCart, Users, Package, Clock } from 'lucide-react'
import { useAuthStore } from '@/store/authStore'
import { OrderAmountChart } from '@/components/common/OrderAmountChart'
import { PublicAdvertisements } from '@/components/common/PublicAdvertisements'
import { usePublicAdvertisements } from '@/components/common/usePublicAdvertisements'
import { AdminDashboardStats } from './AdminDashboardStats'
import { useDashboardStats } from './useDashboardStats'

export function Dashboard() {
  const { isAuthenticated, token, _hasHydrated, user } = useAuthStore()
  if (!_hasHydrated || !isAuthenticated || !token || user?.user_id == null) return null
  return <DashboardContent key={`${user.user_id}:${user.is_admin}`} userId={user.user_id} token={token} isAdmin={user.is_admin} />
}

function DashboardContent({ userId, token, isAdmin }: { userId: number; token: string; isAdmin: boolean }) {
  const { stats, adminSections, trend, loading, errors, blocked, checking, refresh } = useDashboardStats(userId, token, isAdmin)
  const advertisements = usePublicAdvertisements()
  const { loadAds } = advertisements
  useEffect(() => { void loadAds() }, [loadAds])

  const refreshDashboard = () => {
    refresh()
    void loadAds()
  }
  const statCards = [
    { icon: Users, label: '总账号数', value: stats?.total_accounts, color: 'primary' },
    { icon: MessageSquare, label: '总关键词数', value: stats?.total_keywords, color: 'success' },
    { icon: Activity, label: '启用账号数', value: stats?.active_accounts, color: 'warning' },
    { icon: ShoppingCart, label: '总订单数', value: stats?.total_orders, color: 'info' },
    { icon: Calendar, label: '今日回复', value: stats?.today_reply_count, color: 'success' },
    { icon: Clock, label: '昨日回复', value: stats?.yesterday_reply_count, color: 'info' },
    { icon: Shield, label: '可添加账号数', value: stats?.account_limit, color: 'primary' },
    { icon: Package, label: '已用账号数', value: stats?.used_account_count, color: 'warning' },
    { icon: Clock, label: '剩余额度', value: stats?.remaining_account_count, color: 'success' },
  ]
  const colorClasses = {
    primary: 'stat-icon-primary', success: 'stat-icon-success', warning: 'stat-icon-warning', info: 'stat-icon-info',
  }

  return (
    <div className="space-y-3 sm:space-y-4">
      <div className="page-header flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 sm:gap-4">
        <div>
          <h1 className="page-title">仪表盘</h1>
          <p className="page-description">系统概览和统计信息</p>
        </div>
        <button onClick={refreshDashboard} disabled={checking} className="btn-ios-secondary">
          <RefreshCw className={checking ? 'w-4 h-4 animate-spin' : 'w-4 h-4'} />
          <span className="hidden sm:inline">刷新数据</span><span className="sm:hidden">刷新</span>
        </button>
      </div>

      {blocked && <p role="status" className="text-sm text-red-600 dark:text-red-400">
        当前统计权限不可用，请刷新重新核验
      </p>}

      {!isAdmin && !blocked && (
        <div className="space-y-2">
          <div className="relative flex flex-nowrap gap-2 sm:gap-3 overflow-x-auto pb-1 scrollbar-visible" aria-busy={loading.account}>
            {statCards.map((card, index) => {
              const Icon = card.icon
              return (
                <motion.div key={card.label} initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: index * 0.05, duration: 0.2 }} className="stat-card min-w-[132px] sm:min-w-[148px] flex-1">
                  <div className={colorClasses[card.color as keyof typeof colorClasses]}><Icon className="w-6 h-6" /></div>
                  <div className="min-w-0">
                    <p className="stat-value truncate whitespace-nowrap">{card.value ?? '-'}</p>
                    <p className="stat-label truncate whitespace-nowrap">{card.label}</p>
                  </div>
                </motion.div>
              )
            })}
            {loading.account && <div className="absolute inset-0 bg-white/70 dark:bg-slate-900/70 flex items-center justify-center">
              <RefreshCw className="w-5 h-5 animate-spin text-slate-500 dark:text-slate-300" aria-label="加载中" />
            </div>}
          </div>
          {errors.account && <p role="status" className="text-sm text-red-600 dark:text-red-400">{errors.account}</p>}
        </div>
      )}

      <PublicAdvertisements placement="dashboard" {...advertisements} />

      {isAdmin && !blocked && <AdminDashboardStats data={adminSections} loading={loading} errors={errors} />}

      {!blocked && <div className="space-y-2">
        <OrderAmountChart data={trend} loading={loading.trend} onRefresh={() => refresh(true)} />
        {errors.trend && <p role="status" className="text-sm text-red-600 dark:text-red-400">{errors.trend}</p>}
      </div>}
    </div>
  )
}
