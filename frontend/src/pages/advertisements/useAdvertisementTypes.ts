/** 管理、申请和费用配置共用的广告字典加载，失败明确反馈并可重试。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { getAdvertisementStatuses, getAdvertisementTypes } from '@/api/advertisements'
import { useUIStore } from '@/store/uiStore'
import type { ApiResponse } from '@/types'
import { getApiErrorMessage } from '@/utils/apiError'

function useAdvertisementOptions<T extends { value: string; label: string }>(
  fetchOptions: () => Promise<ApiResponse<T[]>>, subject: string, enabled = true,
) {
  const { addToast } = useUIStore()
  const [options, setOptions] = useState<T[]>([])
  const [loading, setLoading] = useState(enabled)
  const [error, setError] = useState('')
  const sequence = useRef(0)
  const reload = useCallback(() => {
    if (!enabled) return
    const requestSequence = ++sequence.current
    setLoading(true)
    setError('')
    const fail = (message: string) => {
      if (requestSequence !== sequence.current) return
      setOptions([])
      setError(message)
      addToast({ type: 'error', message })
    }
    return fetchOptions().then((response) => {
      if (requestSequence !== sequence.current) return
      const data = response?.data
      if (response?.success !== true || !Array.isArray(data) || !data.length
          || data.some((item) => !item || typeof item.value !== 'string' || !item.value.trim()
            || typeof item.label !== 'string' || !item.label.trim())
          || new Set(data.map((item) => item.value)).size !== data.length) {
        fail(response?.success === false && response.message ? response.message : `${subject}加载失败，请重新加载`)
        return
      }
      setOptions(data)
    }, (reason: unknown) => fail(getApiErrorMessage(reason, `${subject}加载失败`)))
      .finally(() => { if (requestSequence === sequence.current) setLoading(false) })
  }, [addToast, enabled, fetchOptions, subject])
  useEffect(() => {
    if (enabled) void reload()
    else { setOptions([]); setLoading(false); setError('') }
    return () => { sequence.current += 1 }
  }, [enabled, reload])
  return { options, loading, error, reload }
}

export function useAdvertisementTypes() {
  const { options, loading, error, reload } = useAdvertisementOptions(getAdvertisementTypes, '广告类型')
  return { adTypeOptions: options, typesLoading: loading, typesError: error, reloadTypes: reload }
}

export function useAdvertisementStatuses(enabled: boolean) {
  const { options, loading, error, reload } = useAdvertisementOptions(getAdvertisementStatuses, '审核状态', enabled)
  return { adStatusOptions: options, statusesLoading: loading, statusesError: error, reloadStatuses: reload }
}
