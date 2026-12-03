/** 管理员总览按统计来源展示独立的加载与失败状态。 */
import { useId } from 'react'
import { Calendar, Loader2, Shield, UserRound } from 'lucide-react'
import type { AdminDashboardResults, AdminDashboardSection } from '@/api/dashboard'
import { RefreshButton } from '@/components/common/RefreshButton'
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
  refreshing: boolean
  onRefresh: () => void
}

/** 刷新中保留上次真实值，加载遮罩只覆盖对应指标。 */
function MetricCard({ metric, loading, errorId }: {
  metric: Metric
  loading: boolean
  errorId?: string
}) {
  const value = metric.value == null
    ? (metric.value === null && metric.format === 'limit' ? '不限' : '-')
    : metric.format === 'amount' ? `¥${metric.value.toFixed(2)}` : metric.value

  return (
    <div
      className="relative min-w-0 rounded-lg border border-slate-100 bg-slate-50 p-2.5 sm:p-3 dark:border-slate-700 dark:bg-slate-800"
      aria-busy={loading}
      aria-describedby={errorId}
    >
      <p className="text-xl sm:text-2xl font-semibold tabular-nums text-slate-900 dark:text-slate-100 [overflow-wrap:anywhere]">{value}</p>
      <p className="mt-1 text-xs sm:text-sm text-slate-500 dark:text-slate-400">{metric.label}</p>
      {loading && (
        <div className="absolute inset-0 rounded-lg bg-white/70 dark:bg-slate-900/70 flex items-center justify-center">
          <Loader2 className="w-5 h-5 motion-safe:animate-spin text-slate-500 dark:text-slate-300" aria-hidden="true" />
        </div>
      )}
    </div>
  )
}

/** 各卡片共用一层网格；错误单独展示，避免占用卡片位置。 */
function MetricGrid({ groups, columns, loading, errors }: Pick<Props, 'loading' | 'errors'> & {
  groups: MetricGroup[]
  columns: string
}) {
  const errorId = useId()
  const failedGroups = new Map<AdminDashboardSection, string[]>()
  for (const { section, metrics } of groups) {
    if (errors[section]) {
      failedGroups.set(section, [...(failedGroups.get(section) ?? []), ...metrics.map(metric => metric.label)])
    }
  }

  return (
    <>
      <div className={`grid grid-cols-2 gap-2 sm:gap-3 max-md:[&>:last-child:nth-child(odd)]:col-span-2 ${columns}`}>
        {groups.flatMap(group => group.metrics.map(metric => (
          <MetricCard
            key={`${group.section}:${metric.label}`}
            metric={metric}
            loading={loading[group.section]}
            errorId={errors[group.section] ? `${errorId}-${group.section}` : undefined}
          />
        )))}
      </div>
      <div
        role="status"
        className={failedGroups.size ? 'space-y-1 text-sm text-red-600 dark:text-red-400 break-words' : 'sr-only'}
      >
        {Array.from(failedGroups, ([section, labels]) => (
          <p key={section} id={`${errorId}-${section}`}>
            {labels.join('、')}：{errors[section]}
          </p>
        ))}
      </div>
    </>
  )
}

/** 将全局、当日和本人指标放入同一管理看板，保留各统计口径。 */
export function AdminDashboardStats({ data, loading, errors, refreshing, onRefresh }: Props) {
  const overview: MetricGroup[] = [
    { section: 'users', metrics: [{ label: '总用户数', value: data.users?.total_users }] },
    { section: 'accounts', metrics: [{ label: '总账号数', value: data.accounts?.total_cookies }] },
    { section: 'accounts', metrics: [{ label: '启用账号数', value: data.accounts?.active_cookies }] },
    { section: 'online', metrics: [{ label: '在线账号数', value: data.online?.online_cookies }] },
    { section: 'accounts', metrics: [{ label: '已配置密码', value: data.accounts?.password_configured }] },
    { section: 'cards', metrics: [{ label: '总卡券数', value: data.cards?.total_cards }] },
    { section: 'keywords', metrics: [
      { label: '全部关键词', value: data.keywords?.total_keywords },
      { label: '启用关键词', value: data.keywords?.active_keywords },
    ] },
    { section: 'all-orders', metrics: [{ label: '全部订单', value: data['all-orders']?.all_orders }] },
    { section: 'effective-orders', metrics: [{ label: '有效订单', value: data['effective-orders']?.total_orders }] },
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
    { title: '全局概览', icon: Shield, groups: overview, columns: 'md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6' },
    { title: '今日表现', icon: Calendar, groups: today, columns: 'md:grid-cols-4 md:max-2xl:[&>:last-child]:col-span-2 2xl:grid-cols-7' },
    { title: '本人回复与额度', icon: UserRound, groups: personal, columns: 'md:grid-cols-3 md:max-lg:[&>:last-child]:col-span-2 lg:grid-cols-5' },
  ]

  return (
    <div className="vben-card">
      <div className="vben-card-header gap-2">
        <h2 className="vben-card-title flex items-center gap-2"><Shield className="w-4 h-4" />管理员统计</h2>
        <RefreshButton label="刷新统计" loading={refreshing} onRefresh={onRefresh} />
      </div>
      <div className="vben-card-body space-y-5">
        {sections.map(section => (
          <section key={section.title} className="space-y-3">
            <h3 className="text-sm font-medium text-slate-700 dark:text-slate-200 flex items-center gap-2">
              <section.icon className="w-4 h-4" />{section.title}
            </h3>
            <MetricGrid groups={section.groups} columns={section.columns} loading={loading} errors={errors} />
          </section>
        ))}
      </div>
    </div>
  )
}
