/** 管理员只读分页公共加载：隔离登录身份、保留已应用条件并展示真实失败。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ApiResponse } from '@/types'
import { useAuthStore } from '@/store/authStore'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage } from '@/utils/apiError'

interface PageResult { page: number; page_size: number }

/** 接收经过响应校验的查询函数及默认条件工厂；返回分页、加载和错误状态。 */
export function useAdminQueryPage<T extends PageResult, F>(
  fetcher: (page: number, size: number, filters: F) => Promise<ApiResponse<T>>,
  initialFilters: () => F,
  subject: string,
) {
  const { user, token, _hasHydrated, isAuthenticated } = useAuthStore()
  const { addToast } = useUIStore()
  const userId = user?.user_id
  const canLoad = _hasHydrated && isAuthenticated && Boolean(token) && Boolean(user?.is_admin)
  const [filters, setFilters] = useState(initialFilters)
  const [snapshot, setSnapshot] = useState<{ data: T; userId: number | undefined } | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const generation = useRef(0)
  const pending = useRef(false)
  const mounted = useRef(false)
  const appliedQuery = useRef({ page: 1, size: 20, filters })

  const isCurrentSession = useCallback(() => {
    const current = useAuthStore.getState()
    return mounted.current && canLoad && current._hasHydrated && current.isAuthenticated
      && Boolean(current.token) && Boolean(current.user?.is_admin) && current.user?.user_id === userId
  }, [canLoad, userId])

  const load = useCallback((page: number, size: number, applied: F) => {
    if (!isCurrentSession() || pending.current) return
    pending.current = true
    appliedQuery.current = { page, size, filters: applied }
    setFilters(applied)
    setLoading(true)
    const requestId = ++generation.current
    const fail = (message: string) => {
      if (requestId !== generation.current || !isCurrentSession()) return
      setError(message)
      addToast({ type: 'error', message })
    }
    void fetcher(page, size, applied).then((response) => {
      if (requestId !== generation.current || !isCurrentSession()) return
      if (!response.success) return fail(response.message || `${subject}查询失败`)
      if (!response.data) return fail(`${subject}响应不完整，请重新查询`)
      setError('')
      setSnapshot({ data: response.data, userId })
      appliedQuery.current = { page: response.data.page, size: response.data.page_size, filters: applied }
    }, (reason: unknown) => fail(getApiErrorMessage(reason, `${subject}查询失败`))).finally(() => {
      if (requestId === generation.current && isCurrentSession()) {
        pending.current = false
        setLoading(false)
      }
    })
  }, [addToast, fetcher, isCurrentSession, subject, userId])

  useEffect(() => {
    mounted.current = true
    const defaults = initialFilters()
    appliedQuery.current = { page: 1, size: 20, filters: defaults }
    setFilters(defaults)
    setSnapshot(null)
    setError('')
    setLoading(false)
    load(1, 20, defaults)
    return () => {
      mounted.current = false
      generation.current += 1
      pending.current = false
    }
  }, [initialFilters, load])

  return { data: canLoad && snapshot && snapshot.userId === userId ? snapshot.data : null,
    filters, loading, error, load, isCurrentSession,
    page: appliedQuery.current.page, pageSize: appliedQuery.current.size }
}
