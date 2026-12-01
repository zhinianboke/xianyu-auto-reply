/** 仪表盘按来源独立加载，取消已过期请求并按登录会话隔离统计结果。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { getAccountStats, getOrderAmountTrend, type AccountStats, type OrderTrendItem } from '@/api/accounts'
import {
  ADMIN_DASHBOARD_SECTIONS, getAdminDashboardSection,
  type AdminDashboardResults, type AdminDashboardSection,
} from '@/api/dashboard'
import { verifyToken } from '@/api/auth'
import { useAuthStore } from '@/store/authStore'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage, isApiForbidden } from '@/utils/apiError'

type Section = 'account' | 'trend' | AdminDashboardSection
type RefreshScope = 'all' | 'stats' | 'trend'
export type DashboardLoading = Record<Section, boolean>
export type DashboardErrors = Partial<Record<Section, string>>
const IDLE = Object.fromEntries(
  ['account', 'trend', ...ADMIN_DASHBOARD_SECTIONS].map(section => [section, false]),
) as DashboardLoading

/** 各组先完成先展示，失败保留上次真实结果，权限拒绝后统一清理并复核。 */
export function useDashboardStats(userId: number, token: string, isAdmin: boolean) {
  const addToast = useUIStore(state => state.addToast)
  const [stats, setStats] = useState<AccountStats | null>(null)
  const [adminSections, setAdminSections] = useState<AdminDashboardResults>({})
  const [trend, setTrend] = useState<OrderTrendItem[] | null>(null)
  const [loading, setLoading] = useState<DashboardLoading>(() => ({
    ...IDLE,
    account: !isAdmin,
    trend: true,
    ...Object.fromEntries(ADMIN_DASHBOARD_SECTIONS.map(section => [section, isAdmin])),
  }))
  const [errors, setErrors] = useState<DashboardErrors>({})
  const [blocked, setBlocked] = useState(false)
  const [checking, setChecking] = useState(false)
  const lifecycle = useRef({ mounted: false, generation: 0, blocked: false, checking: false })
  const latest = useRef<Partial<Record<Section, number>>>({})
  const controllers = useRef<Partial<Record<Section, AbortController>>>({})

  const cancelRequests = useCallback(() => {
    Object.values(controllers.current).forEach(controller => controller?.abort())
    controllers.current = {}
  }, [])

  const refresh = useCallback((scope: RefreshScope = 'all') => {
    const state = lifecycle.current
    const isCurrent = (generation: number) => {
      const auth = useAuthStore.getState()
      return state.mounted && state.generation === generation && auth.isAuthenticated
        && auth.token === token && auth.user?.user_id === userId && auth.user.is_admin === isAdmin
    }

    async function recheckAccess(showInactiveMessage = false) {
      if (state.checking) return
      const generation = state.generation
      state.checking = true
      setChecking(true)
      try {
        const result = await verifyToken()
        if (!isCurrent(generation)) return
        if (result?.authenticated === false) {
          if (showInactiveMessage) {
            addToast({ type: 'error', message: '账号不可用或登录已失效，请重新登录' })
          }
          return
        }
        if (result?.authenticated !== true || result.user_id !== userId || typeof result.is_admin !== 'boolean') {
          throw new Error('暂时无法核验当前账号的权限，请刷新重试')
        }
        if (result.is_admin !== isAdmin) {
          useAuthStore.getState().updateUser({ is_admin: result.is_admin })
          return
        }
        state.blocked = false
        setBlocked(false)
        load('all', false)
      } catch (error) {
        if (isCurrent(generation)) {
          addToast({ type: 'error', message: getApiErrorMessage(error, '暂时无法核验权限，请刷新重试') })
        }
      } finally {
        if (isCurrent(generation)) {
          state.checking = false
          setChecking(false)
        }
      }
    }

    function load(target: RefreshScope, recheckOnDenial: boolean) {
      const generation = state.generation
      async function loadSection<T>(
        section: Section, request: (signal: AbortSignal) => Promise<T>, apply: (data: T) => void, fallback: string,
      ) {
        controllers.current[section]?.abort()
        const controller = new AbortController()
        controllers.current[section] = controller
        const attempt = (latest.current[section] || 0) + 1
        latest.current[section] = attempt
        const isLatest = () => isCurrent(generation) && latest.current[section] === attempt
        setLoading(value => ({ ...value, [section]: true }))
        setErrors(value => ({ ...value, [section]: undefined }))
        try {
          const result = await request(controller.signal)
          if (!isLatest()) return false
          apply(result)
          return true
        } catch (error) {
          if (!isLatest() || controller.signal.aborted) return false
          if (isApiForbidden(error)) {
            state.generation += 1
            state.blocked = true
            cancelRequests()
            setStats(null)
            setAdminSections({})
            setTrend(null)
            setErrors({})
            setLoading(IDLE)
            setBlocked(true)
            addToast({ type: 'error', message: '当前权限无法查看这些统计，请确认账号状态后刷新' })
            if (recheckOnDenial) void recheckAccess()
          } else {
            const message = getApiErrorMessage(error, fallback)
            setErrors(value => ({ ...value, [section]: message }))
            addToast({ type: 'error', message })
          }
          return false
        } finally {
          if (controllers.current[section] === controller) delete controllers.current[section]
          if (isLatest()) setLoading(value => ({ ...value, [section]: false }))
        }
      }
      const requests: Promise<boolean>[] = []
      if (target !== 'trend') {
        if (isAdmin) {
          requests.push(...ADMIN_DASHBOARD_SECTIONS.map(section => (
            loadSection(section, signal => getAdminDashboardSection(section, signal), result => {
              setAdminSections(value => ({ ...value, [section]: result }))
            }, '加载管理员统计失败')
          )))
        } else {
          requests.push(loadSection('account', getAccountStats, setStats, '加载统计数据失败'))
        }
      }
      if (target !== 'stats') {
        requests.push(loadSection('trend', getOrderAmountTrend, setTrend, '加载订单金额趋势失败'))
      }
      if (target !== 'all') {
        void Promise.all(requests).then(results => {
          if (isCurrent(generation) && results.every(Boolean)) {
            addToast({ type: 'success', message: target === 'stats' ? '统计已刷新' : '订单趋势已刷新' })
          }
        })
      }
    }

    if (!isCurrent(state.generation)) return
    if (state.blocked) void recheckAccess(true)
    else load(scope, true)
  }, [userId, token, isAdmin, addToast, cancelRequests])

  useEffect(() => {
    const state = lifecycle.current
    state.mounted = true
    state.blocked = false
    state.checking = false
    setStats(null)
    setAdminSections({})
    setTrend(null)
    setErrors({})
    setBlocked(false)
    setChecking(false)
    refresh()
    return () => {
      state.mounted = false
      state.generation += 1
      cancelRequests()
    }
  }, [refresh, cancelRequests])

  const statsLoading = isAdmin ? ADMIN_DASHBOARD_SECTIONS.some(section => loading[section]) : loading.account
  return { stats, adminSections, trend, loading, statsLoading, errors, blocked, checking, refresh }
}
