/**
 * 用户登录日志页面
 *
 * 功能：
 * 1. 展示系统用户登录本系统的每一次尝试（成功 / 失败都会有一条记录）
 * 2. 支持按关键字（登录账号）、客户端 IP、登录方式、登录结果、时间区间筛选与后端分页
 * 3. 仅管理员可访问，可查看全部用户的登录记录（由后端按权限限制）
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertTriangle, Loader2, LogIn, RefreshCw, RotateCcw, Search } from 'lucide-react'

import {
  getUserLoginLogs,
  LOGIN_METHOD_LABELS,
  type UserLoginLog,
  type UserLoginLogQuery,
  type UserLoginResultOption,
} from '@/api/userLoginLogs'
import { Loading } from '@/components/common/Loading'
import { Pager } from '@/components/common/Pager'
import { useViewportContentHeight } from '@/components/common/useViewportContentHeight'
import { useAuthStore } from '@/store/authStore'
import { useUIStore } from '@/store/uiStore'
import { getBeijingTodayDateRange } from '@/utils/date'
import { getApiErrorMessage } from '@/utils/request'
import { UserAnomaliesModal } from './UserAnomaliesModal'

// 登录方式下拉选项（中文名称统一来自 api 模块，避免页面硬编码）
const LOGIN_METHOD_OPTIONS = Object.entries(LOGIN_METHOD_LABELS).map(([value, label]) => ({ value, label }))

type LogFilters = Omit<UserLoginLogQuery, 'page' | 'pageSize'>

/** 自动续期不改变管理员身份；失去权限或切换用户时丢弃本页状态。 */
function getAdminUserId({ _hasHydrated, isAuthenticated, token, user }: ReturnType<typeof useAuthStore.getState>) {
  return _hasHydrated && isAuthenticated && token && user?.is_admin ? user.user_id : null
}

export function UserLoginLogs() {
  const adminId = useAuthStore(getAdminUserId)
  return adminId === null ? null : <UserLoginLogsPage key={adminId} adminId={adminId} />
}

function UserLoginLogsPage({ adminId }: { adminId: number }) {
  const { containerRef, height } = useViewportContentHeight<HTMLDivElement>()
  const { addToast } = useUIStore()

  const [loading, setLoading] = useState(true)
  const [pageData, setPageData] = useState<{ logs: UserLoginLog[]; total: number } | null>(null)
  const [errorMessage, setErrorMessage] = useState('')
  const pendingRequest = useRef<symbol | null>(null)
  const [showAnomalies, setShowAnomalies] = useState(false)

  // 查询条件
  const [keyword, setKeyword] = useState('')
  const [clientIp, setClientIp] = useState('')
  const [loginMethod, setLoginMethod] = useState('')
  const [loginResult, setLoginResult] = useState('')
  const [resultOptions, setResultOptions] = useState<UserLoginResultOption[]>([])
  // 首次查询和表单共用同一日期快照，跨北京时间零点时也保持一致。
  const [initialFilters] = useState(getBeijingTodayDateRange)
  const [appliedFilters, setAppliedFilters] = useState<LogFilters>(initialFilters)
  const [startDate, setStartDate] = useState(initialFilters.start_date)
  const [endDate, setEndDate] = useState(initialFilters.end_date)

  // 分页
  const [currentPage, setCurrentPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)

  // 翻页、切换条数和刷新复用已提交条件；只接受当前页面、当前管理员的请求结果。
  const loadLogs = useCallback((nextPage: number, nextPageSize: number, filters: LogFilters) => {
    if (pendingRequest.current || getAdminUserId(useAuthStore.getState()) !== adminId) return
    const requestId = Symbol()
    pendingRequest.current = requestId
    setLoading(true)
    setErrorMessage('')
    setPageData(null)
    setAppliedFilters(filters)
    setCurrentPage(nextPage)
    setPageSize(nextPageSize)

    const isCurrent = () => pendingRequest.current === requestId && getAdminUserId(useAuthStore.getState()) === adminId
    const fail = (message: string) => {
      if (!isCurrent()) return
      setErrorMessage(message)
      addToast({ type: 'error', message })
    }
    const fetchPage = async (page: number): Promise<void> => {
      const result = await getUserLoginLogs({ ...filters, page, pageSize: nextPageSize })
      if (!isCurrent()) return
      if (!result || typeof result !== 'object') return fail('用户登录日志响应不完整，请重新加载')
      if (!result.success) return fail(result.message || '加载用户登录日志失败')

      const { data, total, result_options: options } = result
      if (!Array.isArray(data) || typeof total !== 'number' || !Number.isInteger(total) || total < 0
        || data.some((log) => !log || !Number.isInteger(log.id) || typeof log.success !== 'boolean')) {
        return fail('用户登录日志响应不完整，请重新加载')
      }
      if (!Array.isArray(options) || options.length !== 2
        || !options.every((option) => option && typeof option.label === 'string' && option.label.trim()
          && typeof option.enabled === 'boolean')
        || !options.some((option) => option.value === 'success')
        || !options.some((option) => option.value === 'failure')) {
        return fail('登录结果字典响应不完整，请重新加载')
      }
      setResultOptions(options)
      if (page > Math.max(1, Math.ceil(total / nextPageSize))) {
        // 日志数量变化后原页可能消失；保留筛选条件，只回第一页补查一次。
        setCurrentPage(1)
        if (total > 0) return fetchPage(1)
      }
      if ((total === 0) !== (data.length === 0)) {
        return fail('用户登录日志数量已变化，请刷新后重试')
      }
      setPageData({ logs: data, total })
    }
    void fetchPage(nextPage)
      .catch((error: unknown) => fail(getApiErrorMessage(error, '加载用户登录日志失败')))
      .finally(() => {
        if (isCurrent()) {
          pendingRequest.current = null
          setLoading(false)
        }
      })
  }, [addToast, adminId])

  useEffect(() => {
    loadLogs(1, 20, initialFilters)
    return () => { pendingRequest.current = null }
  }, [initialFilters, loadLogs])

  // 查询按钮
  const handleSearch = () => {
    if (pendingRequest.current) return
    const filters: LogFilters = {
      keyword: keyword.trim() || undefined,
      client_ip: clientIp.trim() || undefined,
      login_method: loginMethod || undefined,
      login_result: loginResult || undefined,
      start_date: startDate || undefined,
      end_date: endDate || undefined,
    }
    loadLogs(1, pageSize, filters)
  }

  // 重置按钮
  const handleReset = () => {
    if (pendingRequest.current) return
    setKeyword('')
    setClientIp('')
    setLoginMethod('')
    setLoginResult('')
    setStartDate('')
    setEndDate('')
    loadLogs(1, pageSize, {})
  }

  const hasFilters = Object.values(appliedFilters).some(Boolean)
  const logs = pageData?.logs ?? []

  const renderResult = (success: boolean) => (
    <span
      className={
        success
          ? 'inline-block text-xs px-2 py-1 rounded whitespace-nowrap bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400'
          : 'inline-block text-xs px-2 py-1 rounded whitespace-nowrap bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400'
      }
    >
      {resultOptions.find((option) => option.value === (success ? 'success' : 'failure'))?.label ?? '-'}
    </span>
  )

  const renderLoginMethod = (method: string) => LOGIN_METHOD_LABELS[method] || method || '-'

  return (
    <div ref={containerRef} style={{ height }} className="flex min-h-0 flex-col gap-4 overflow-hidden" aria-busy={loading}>
      {/* Header */}
      <div className="flex shrink-0 flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="page-title">用户登录日志</h1>
          <p className="page-description">
            查看系统用户登录本系统的每一次尝试结果（仅管理员可见）
          </p>
        </div>
        <div className="flex gap-3 flex-wrap">
          <button type="button" onClick={() => setShowAnomalies(true)} className="btn-ios-primary">
            <AlertTriangle className="w-4 h-4" />异常用户
          </button>
          <button type="button" onClick={() => loadLogs(currentPage, pageSize, appliedFilters)} disabled={loading} className="btn-ios-secondary">
            {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />}
            刷新
          </button>
        </div>
      </div>

      {/* 查询条件 */}
      <div className="vben-card max-h-[42%] shrink-0 overflow-y-auto">
        <div className="vben-card-body">
          <form
            className="flex flex-wrap items-end gap-4"
            onSubmit={(event) => {
              event.preventDefault()
              handleSearch()
            }}
          >
            <div className="input-group min-w-0 basis-[calc(50%-0.5rem)] sm:min-w-[160px] sm:basis-auto">
              <label className="input-label">关键字</label>
              <input
                type="text"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="登录账号 / 用户ID"
                className="input-ios"
              />
            </div>
            <div className="input-group min-w-0 basis-[calc(50%-0.5rem)] sm:min-w-[160px] sm:basis-auto">
              <label htmlFor="user-login-client-ip" className="input-label">客户端 IP</label>
              <input
                id="user-login-client-ip"
                type="text"
                value={clientIp}
                onChange={(e) => setClientIp(e.target.value)}
                placeholder="完整 IP 或地址片段"
                className="input-ios"
              />
            </div>
            <div className="input-group min-w-0 basis-[calc(50%-0.5rem)] sm:basis-auto">
              <label className="input-label">登录方式</label>
              <select
                value={loginMethod}
                onChange={(e) => setLoginMethod(e.target.value)}
                className="input-ios"
              >
                <option value="">全部方式</option>
                {LOGIN_METHOD_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <div className="input-group min-w-0 basis-[calc(50%-0.5rem)] sm:basis-auto">
              <label htmlFor="user-login-result" className="input-label">登录结果</label>
              <select
                id="user-login-result"
                value={loginResult}
                onChange={(e) => setLoginResult(e.target.value)}
                disabled={resultOptions.length === 0}
                className="input-ios"
              >
                <option value="">全部结果</option>
                {resultOptions.filter((option) => option.enabled || option.value === loginResult).map((option) => (
                  <option key={option.value} value={option.value} disabled={!option.enabled}>
                    {option.label}{!option.enabled && '（已停用）'}
                  </option>
                ))}
              </select>
            </div>
            <div className="input-group min-w-0 basis-[calc(50%-0.5rem)] sm:basis-auto">
              <label className="input-label">开始日期</label>
              <input
                type="date"
                value={startDate}
                onChange={(e) => setStartDate(e.target.value)}
                className="input-ios"
              />
            </div>
            <div className="input-group min-w-0 basis-[calc(50%-0.5rem)] sm:basis-auto">
              <label className="input-label">结束日期</label>
              <input
                type="date"
                value={endDate}
                onChange={(e) => setEndDate(e.target.value)}
                className="input-ios"
              />
            </div>
            <div className="ml-auto flex gap-3">
              <button type="submit" disabled={loading} className="btn-ios-primary">
                {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Search className="w-4 h-4" />}
                查询
              </button>
              {hasFilters && (
                <button type="button" onClick={handleReset} disabled={loading} className="btn-ios-secondary">
                  <RotateCcw className="w-4 h-4" />
                  重置
                </button>
              )}
            </div>
          </form>
        </div>
      </div>

      {/* 日志列表 */}
      <div className="vben-card relative flex min-h-0 flex-1 flex-col overflow-hidden">
        {loading && (
          <div role="status" className="absolute inset-0 z-20 flex items-center justify-center rounded-lg bg-white/80 dark:bg-slate-900/80">
            <Loading text="加载中..." />
          </div>
        )}
        <div className="vben-card-header flex-shrink-0">
          <h2 className="vben-card-title">
            <LogIn className="w-4 h-4 text-blue-500" />
            登录记录
          </h2>
          {pageData && <span className="badge-primary">{pageData.total} 条记录</span>}
        </div>

        {/* 表格容器：固定高度 + 内部滚动 + 表头吸顶 */}
        <div className="table-scroll">
          <table className="table-ios">
            <thead>
              <tr>
                <th className="min-w-[80px]">用户ID</th>
                <th className="min-w-[160px]">登录账号</th>
                <th className="min-w-[110px]">登录方式</th>
                <th className="min-w-[80px]">登录结果</th>
                <th className="min-w-[130px]">客户端IP</th>
                <th className="min-w-[220px]">结果说明</th>
                <th className="min-w-[170px]">时间</th>
              </tr>
            </thead>
            <tbody>
              {!loading && logs.length === 0 ? (
                <tr>
                  <td colSpan={7} className="text-center py-8 text-slate-500 dark:text-slate-400">
                    <div className="flex flex-col items-center gap-2">
                      <LogIn className="w-8 h-8 text-slate-300 dark:text-slate-600" />
                      {errorMessage
                        ? <p role="alert" className="text-red-700 dark:text-red-300">{errorMessage}</p>
                        : <p>{hasFilters ? '未找到符合条件的用户登录日志' : '暂无用户登录日志'}</p>}
                    </div>
                  </td>
                </tr>
              ) : (
                logs.map((log) => (
                  <tr key={log.id}>
                    <td className="whitespace-nowrap">{log.owner_id ?? '-'}</td>
                    <td className="whitespace-nowrap">{log.login_account || '-'}</td>
                    <td className="whitespace-nowrap">{renderLoginMethod(log.login_method)}</td>
                    <td className="whitespace-nowrap">{renderResult(log.success)}</td>
                    <td className="whitespace-nowrap">{log.client_ip || '-'}</td>
                    <td className="max-w-[320px] text-slate-500 dark:text-slate-400">
                      <span className="block truncate cursor-help" title={log.result_message || ''}>
                        {log.result_message || '-'}
                      </span>
                    </td>
                    <td className="text-slate-500 dark:text-slate-400 text-sm whitespace-nowrap">
                      {log.created_at ? new Date(log.created_at).toLocaleString() : '-'}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {/* 分页 */}
        {pageData && pageData.total > 0 && (
          <div className="max-h-[65%] shrink-0 overflow-y-auto sm:max-h-[50%]">
            <Pager
              page={currentPage}
              pageSize={pageSize}
              total={pageData.total}
              loading={loading}
              onPageChange={(page) => loadLogs(page, pageSize, appliedFilters)}
              onPageSizeChange={(size) => loadLogs(1, size, appliedFilters)}
            />
          </div>
        )}
      </div>
      {showAnomalies && <UserAnomaliesModal onClose={() => setShowAnomalies(false)} />}
    </div>
  )
}
