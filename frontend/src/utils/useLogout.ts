/** 网页退出的公共流程：后端撤销成功或明确无效后清理凭证，故障保留重试能力。 */
import { useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { logout } from '@/api/auth'
import { useAuthStore } from '@/store/authStore'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage } from './apiError'
import { isSameLoginSession } from './authSession'

export function useLogout() {
  const navigate = useNavigate()
  const addToast = useUIStore((state) => state.addToast)
  const pending = useRef(false)
  const [loggingOut, setLoggingOut] = useState(false)

  const handleLogout = () => {
    if (pending.current) return
    pending.current = true
    setLoggingOut(true)
    const access = localStorage.getItem('auth_token')
    const refresh = localStorage.getItem('refresh_token')
    const revision = useAuthStore.getState().beginLogout()
    void logout().then((result) => {
      const current = useAuthStore.getState()
      if (current.authRevision !== revision) return
      const latestAccess = localStorage.getItem('auth_token')
      const latestRefresh = localStorage.getItem('refresh_token')
      if ((latestAccess !== access || latestRefresh !== refresh)
        && !isSameLoginSession(access || refresh, latestAccess || latestRefresh)) return
      if (result.success || result.code === 401) {
        current.clearAuth()
        navigate('/login', { replace: true })
        addToast({ type: result.success ? 'success' : 'info', message: result.message
          || (result.success ? '已退出登录' : '登录状态已失效，已清除本地凭证') })
      } else {
        addToast({ type: 'error', message: result.message || '退出登录失败，请稍后重试' })
      }
    }).catch((error: unknown) => {
      if (useAuthStore.getState().authRevision === revision) {
        addToast({ type: 'error', message: getApiErrorMessage(error, '退出登录失败，请稍后重试') })
      }
    }).finally(() => {
      if (useAuthStore.getState().authRevision === revision) useAuthStore.getState().finishLogout()
      pending.current = false
      setLoggingOut(false)
    })
  }

  return { loggingOut, handleLogout }
}
