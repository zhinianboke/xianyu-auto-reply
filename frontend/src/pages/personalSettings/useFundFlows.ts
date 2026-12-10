/** 资金流水查询状态：复用独立页和弹窗，屏蔽关闭或切换用户后的旧响应。 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import { getFundFlows, type FundFlowListResponse } from '@/api/distribution'
import { getMyFundFlows, getUserFundFlows, type FundFlowTypeOption } from '@/api/adminFundFlows'
import { ApiBusinessError, getApiErrorMessage } from '@/utils/apiError'
import { useUIStore } from '@/store/uiStore'

export interface FundFlowFilters { flowType: string; scene: string; description: string; username?: string }
export const EMPTY_FUND_FLOW_FILTERS: FundFlowFilters = { flowType: '', scene: '', description: '' }
type FundFlowData = FundFlowListResponse
type FundFlowScope = 'distribution' | 'self' | 'user'

/** 仅在明确按回车提交时查询，输入法确认候选字和长按回车不提交。 */
export function submitFundFlowSearchOnEnter(event: KeyboardEvent<HTMLInputElement>, search: () => void) {
  if (event.key !== 'Enter' || event.repeat || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return
  event.preventDefault()
  search()
}

/** 个人和用户管理分别绑定当前会话和选中用户，独立页保留原查询范围。 */
export function useFundFlows(visible: boolean, scope: FundFlowScope, userId?: number) {
  const addToast = useUIStore(state => state.addToast)
  const [data, setData] = useState<FundFlowData | null>(null)
  const [loading, setLoading] = useState(true)
  const [types, setTypes] = useState<FundFlowTypeOption[]>([])
  const [scenes, setScenes] = useState<FundFlowTypeOption[]>([])
  const [error, setError] = useState('')
  // 查询位置独立于结果保存，错误清空列表时仍能原页、原条数重试。
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const tableScrollRef = useRef<HTMLDivElement>(null)
  const mounted = useRef(false)
  const generation = useRef(0)

  /** 请求按用户隔离，失败清空过期结果并展示真实错误，不生成兜底数据。 */
  const load = useCallback((page: number, pageSize: number, filters: FundFlowFilters) => {
    if (!mounted.current) return
    const requestGeneration = ++generation.current
    setPage(page)
    setPageSize(pageSize)
    setLoading(true)
    setError('')
    const request: Promise<FundFlowData> = scope === 'distribution'
      ? getFundFlows(page, pageSize, filters.flowType, filters.username ?? '', filters.description, filters.scene).then(result => {
          const response = result as FundFlowListResponse & { success?: boolean; message?: string; code?: number }
          if (response?.success === false) throw new ApiBusinessError(response.message || '资金流水查询失败', response.code)
          return result
        })
      : (scope === 'self'
          ? getMyFundFlows(page, pageSize, filters.flowType, filters.description, filters.scene)
          : typeof userId === 'number' && Number.isSafeInteger(userId) && userId > 0
            ? getUserFundFlows(userId, page, pageSize, filters.flowType, filters.description, filters.scene)
            : Promise.reject(new ApiBusinessError('目标用户无效，请重新选择用户'))
        ).then(response => {
          if (!response?.success || !response.data) throw new ApiBusinessError(response?.message || '资金流水查询失败', response?.code)
          return response.data
        })
    void request.then(result => {
      if (mounted.current && requestGeneration === generation.current) {
        if (!result || !Array.isArray(result.list)
          || ![result.page, result.page_size, result.total, result.total_pages].every(Number.isSafeInteger)
          || !(result.page >= 1) || !(result.page_size >= 1) || !(result.total >= 0) || !(result.total_pages >= 0)
          || !Array.isArray(result.types) || !Array.isArray(result.scenes)) {
          throw new ApiBusinessError('资金流水响应不完整，请刷新重试')
        }
        setData(result)
        setPage(result.page)
        setPageSize(result.page_size)
        if (result.types) setTypes(result.types)
        setScenes(result.scenes)
      }
    }).catch(reason => {
      if (!mounted.current || requestGeneration !== generation.current) return
      const message = getApiErrorMessage(reason, '加载资金流水失败，请检查网络后重试')
      setData(null)
      setError(message)
      addToast({ type: 'error', message })
    }).finally(() => {
      if (mounted.current && requestGeneration === generation.current) setLoading(false)
    })
  }, [scope, userId, addToast])

  useEffect(() => {
    mounted.current = visible
    setData(null)
    setTypes([])
    setScenes([])
    setError('')
    setPage(1)
    setPageSize(20)
    if (visible) load(1, 20, EMPTY_FUND_FLOW_FILTERS)
    return () => { mounted.current = false; generation.current += 1 }
  }, [visible, load])

  // 新结果渲染后回到表格首行，不改变横向滚动位置，也不滚动整个页面。
  useLayoutEffect(() => {
    if (data && tableScrollRef.current) tableScrollRef.current.scrollTop = 0
  }, [data])

  return { data, types, scenes, page, pageSize, loading, error, load, tableScrollRef }
}
