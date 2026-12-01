/** 管理员总览按统计来源展示独立的加载与失败状态。 */
import { Calendar, Loader2, Shield, UserRound } from 'lucide-react'
import type { AdminDashboardResults, AdminDashboardSection } from '@/api/dashboard'
import type { DashboardErrors, DashboardLoading } from './useDashboardStats'

interface Metric {
  label: string
  value: number | null | undefined
  format?: 'amount' | 'limit'
}

interface MetricGroup {
  section: AdminDashboardSection
  metrics: Metric[]
}

interface Props {
  data: AdminDashboardResults
  loading: DashboardLoading
  errors: DashboardErrors
}

/** 一组查询只影响自己的指标，刷新中保留上次真实值并显示加载遮罩。 */
function MetricGroupCards({ group, loading, error }: {
  group: MetricGroup
  loading: boolean
  error?: string
}) {
  return (
    <div className="relative space-y-2 rounded-lg" aria-busy={loading}>
      <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
        {group.metrics.map(metric => {
          const value = metric.value == null
            ? (metric.value === null && metric.format === 'limit' ? '不限' : '-')
            : metric.format === 'amount' ? `¥${metric.value.toFixed(2)}` : metric.value
          return (
            <div key={metric.label} className="p-3 rounded-lg bg-slate-50 dark:bg-slate-800 border border-slate-100 dark:border-slate-700">
              <p className="text-xl sm:text-2xl font-semibold text-slate-900 dark:text-slate-100 truncate">{value}</p>
              <p className="text-xs sm:text-sm text-slate-500 dark:text-slate-400 mt-1">{metric.label}</p>
            </div>
          )
        })}
      </div>
      {error && <p role="status" className="text-sm text-red-600 dark:text-red-400 break-words">{error}</p>}
      {loading && (
        <div className="absolute inset-0 rounded-lg bg-white/70 dark:bg-slate-900/70 flex items-center justify-center">
          <Loader2 className="w-5 h-5 animate-spin text-slate-500 dark:text-slate-300" aria-label="加载中" />
        </div>
      )}
    </div>
  )
}

/** 将全局、当日和本人指标放入同一管理看板，保留各统计口径。 */
export function AdminDashboardStats({ data, loading, errors }: Props) {
  const overview: MetricGroup[] = [
    { section: 'accounts', metrics: [
      { label: '总账号数', value: data.accounts?.total_cookies },
      { label: '启用账号数', value: data.accounts?.active_cookies },
      { label: '已配置密码', value: data.accounts?.password_configured },
    ] },
    { section: 'users', metrics: [{ label: '总用户数', value: data.users?.total_users }] },
    { section: 'cards', metrics: [{ label: '总卡券数', value: data.cards?.total_cards }] },
    { section: 'keywords', metrics: [
      { label: '全部关键词', value: data.keywords?.total_keywords },
      { label: '启用关键词', value: data.keywords?.active_keywords },
    ] },
    { section: 'orders', metrics: [
      { label: '全部订单', value: data.orders?.all_orders },
      { label: '有效订单', value: data.orders?.total_orders },
    ] },
    { section: 'online', metrics: [{ label: '在线账号数', value: data.online?.online_cookies }] },
    { section: 'replies', metrics: [
      { label: '今日回复', value: data.replies?.today_reply_count },
      { label: '昨日回复', value: data.replies?.yesterday_reply_count },
    ] },
  ]
  const today: MetricGroup[] = [
    { section: 'users', metrics: [{ label: '今日新增用户', value: data.users?.today_users }] },
    { section: 'accounts', metrics: [{ label: '今日新增账号', value: data.accounts?.today_accounts }] },
    { section: 'today-orders', metrics: [
      { label: '今日订单', value: data['today-orders']?.today_orders },
      { label: '今日订单金额', value: data['today-orders']?.today_amount, format: 'amount' },
      { label: '今日已发货', value: data['today-orders']?.today_shipped },
      { label: '今日待处理', value: data['today-orders']?.today_pending },
    ] },
    { section: 'today-agent-orders', metrics: [
      { label: '今日代销订单', value: data['today-agent-orders']?.today_agent_orders },
    ] },
  ]
  const personal: MetricGroup[] = [
    { section: 'personal-replies', metrics: [
      { label: '本人今日回复', value: data['personal-replies']?.today_reply_count },
      { label: '本人昨日回复', value: data['personal-replies']?.yesterday_reply_count },
    ] },
    { section: 'limits', metrics: [
      { label: '可添加账号数', value: data.limits?.account_limit, format: 'limit' },
      { label: '已用账号数', value: data.limits?.used_count },
      { label: '剩余额度', value: data.limits?.remaining_count, format: 'limit' },
    ] },
  ]
  const sections = [
    { title: '全局概览', icon: Shield, groups: overview },
    { title: '今日表现', icon: Calendar, groups: today },
    { title: '本人回复与额度', icon: UserRound, groups: personal },
  ]

  return (
    <div className="vben-card">
      <div className="vben-card-header">
        <h2 className="vben-card-title flex items-center gap-2"><Shield className="w-4 h-4" />管理员统计</h2>
      </div>
      <div className="vben-card-body space-y-5">
        {sections.map(section => (
          <section key={section.title} className="space-y-3">
            <h3 className="text-sm font-medium text-slate-700 dark:text-slate-200 flex items-center gap-2">
              <section.icon className="w-4 h-4" />{section.title}
            </h3>
            <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-3 items-start">
              {section.groups.map(group => (
                <MetricGroupCards key={group.section} group={group} loading={loading[group.section]} error={errors[group.section]} />
              ))}
            </div>
          </section>
        ))}
      </div>
    </div>
  )
}
