import { create } from 'zustand'
import { persist, createJSONStorage } from 'zustand/middleware'
import type { User } from '@/types'
import { isSameLoginSession } from '@/utils/authSession'

interface AuthState {
  token: string | null
  refreshToken: string | null
  user: User | null
  isAuthenticated: boolean
  _hasHydrated: boolean
  authRevision: number
  isLoggingOut: boolean
  beginLogout: () => number
  finishLogout: () => void
  setAuth: (token: string, refreshToken: string, user: User, expectedRevision?: number) => boolean
  clearAuth: () => void
  updateUser: (user: Partial<User>) => void
  setHasHydrated: (state: boolean) => void
  updateTokens: (token: string, refreshToken: string) => void
}

/** 返回已登录管理员的用户 ID；续期不改变身份，退出或失去权限时返回空值。 */
export function selectAdminUserId({ _hasHydrated, isAuthenticated, token, user }: AuthState): number | null {
  return _hasHydrated && isAuthenticated && token && user?.is_admin ? user.user_id : null
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      token: null,
      refreshToken: null,
      user: null,
      isAuthenticated: false,
      _hasHydrated: false,
      authRevision: 0,
      isLoggingOut: false,

      // 开始退出即使所有在途刷新作废；失败时仍保留凭证供用户重试退出。
      beginLogout: () => {
        let revision = 0
        set((state) => {
          revision = state.authRevision + 1
          return { authRevision: revision, isLoggingOut: true }
        })
        return revision
      },
      finishLogout: () => set({ isLoggingOut: false }),

      setAuth: (token, refreshToken, user, expectedRevision) => {
        const current = useAuthStore.getState()
        if (current.isLoggingOut || (expectedRevision !== undefined && (
          current.authRevision !== expectedRevision
          || localStorage.getItem('auth_token') !== token
          || (localStorage.getItem('refresh_token') || '') !== refreshToken
        ))) return false
        localStorage.setItem('auth_token', token)
        localStorage.setItem('refresh_token', refreshToken)
        localStorage.setItem('user_info', JSON.stringify(user))
        // 注意：此处不清除弹窗公告会话标记。
        // setAuth 在每次刷新页面验证 token 后也会被调用，若在此清除标记，
        // 会导致刷新后公告重复弹出。清除标记的逻辑放在真正的登录成功处（Login.tsx）。
        set((state) => ({ token, refreshToken, user, isAuthenticated: true,
          authRevision: expectedRevision === undefined ? state.authRevision + 1 : state.authRevision,
          isLoggingOut: false }))
        return true
      },

      clearAuth: () => {
        localStorage.removeItem('auth_token')
        localStorage.removeItem('refresh_token')
        localStorage.removeItem('user_info')
        set((state) => ({ token: null, refreshToken: null, user: null, isAuthenticated: false,
          authRevision: state.authRevision + 1, isLoggingOut: false }))
        localStorage.removeItem('auth-storage')
      },

      updateUser: (userData) => {
        const current = useAuthStore.getState()
        if (!current.isAuthenticated || current.isLoggingOut
          || localStorage.getItem('auth_token') !== current.token) return
        set((state) => {
          const newUser = state.user ? { ...state.user, ...userData } : null
          if (newUser) {
            localStorage.setItem('user_info', JSON.stringify(newUser))
          }
          return { user: newUser }
        })
      },

      setHasHydrated: (hydrated) => {
        set({ _hasHydrated: hydrated })
      },

      updateTokens: (token, refreshToken) => {
        const state = useAuthStore.getState()
        if (!state.isAuthenticated || state.isLoggingOut) return
        localStorage.setItem('auth_token', token)
        localStorage.setItem('refresh_token', refreshToken)
        set({ token, refreshToken })
      },
    }),
    {
      name: 'auth-storage',
      storage: createJSONStorage(() => localStorage),
      // 只持久化token和refreshToken，user从localStorage单独读取
      partialize: (state) => ({ 
        token: state.token,
        refreshToken: state.refreshToken,
        isAuthenticated: state.isAuthenticated 
      }),
      onRehydrateStorage: () => {
        return (state, error) => {
          if (error) {
            console.error('Failed to rehydrate auth store:', error)
            return
          }
          if (state?.token) {
            localStorage.setItem('auth_token', state.token)
          }
          if (state?.refreshToken) {
            localStorage.setItem('refresh_token', state.refreshToken)
          }
          // 从localStorage读取user信息，使用setTimeout避免循环引用
          setTimeout(() => {
            const userInfoStr = localStorage.getItem('user_info')
            if (userInfoStr) {
              try {
                const user = JSON.parse(userInfoStr)
                useAuthStore.setState({ user, _hasHydrated: true })
              } catch (e) {
                console.error('Failed to parse user_info:', e)
                useAuthStore.setState({ _hasHydrated: true })
              }
            } else {
              useAuthStore.setState({ _hasHydrated: true })
            }
          }, 0)
        }
      },
      version: 2,
      migrate: (persistedState: any, version: number) => {
        if (version < 2) {
          // 清除旧版本数据
          localStorage.removeItem('user_info')
          return {
            token: null,
            refreshToken: null,
            isAuthenticated: false,
            _hasHydrated: false,
          }
        }
        return persistedState
      },
    }
  )
)

// 同源其他标签页退出后清除内存会话，避免后续请求重新使用旧凭证。
if (typeof window !== 'undefined') {
  window.addEventListener('storage', (event) => {
    const current = useAuthStore.getState()
    if (!current.isAuthenticated || ![null, 'auth-storage', 'auth_token', 'refresh_token'].includes(event.key)) return
    const token = localStorage.getItem('auth_token')
    const refreshToken = localStorage.getItem('refresh_token')
    if (token === null && refreshToken === null) {
      current.clearAuth()
      return
    }
    if (!token || !refreshToken) return
    // 只接受其他标签页已完整保存的一组凭证；半写入状态等下一次 storage 事件。
    try {
      const stored = JSON.parse(localStorage.getItem('auth-storage') || 'null')?.state
      const user = JSON.parse(localStorage.getItem('user_info') || 'null') as User | null
      if (!stored?.isAuthenticated || stored.token !== token || stored.refreshToken !== refreshToken
        || !user || !Number.isSafeInteger(user.user_id) || user.user_id <= 0) return
      if (current.token !== token || current.refreshToken !== refreshToken || current.user?.user_id !== user.user_id) {
        if (current.isLoggingOut && current.user?.user_id === user.user_id
          && isSameLoginSession(current.token || current.refreshToken, token)) {
          // 同会话刷新不取消退出；失败时也保留最新凭证供重试。
          useAuthStore.setState({ token, refreshToken, user })
          return
        }
        // 其他标签页已经完成新登录时，不让迟到的旧退出响应清除新凭证。
        if (current.isLoggingOut) current.finishLogout()
        useAuthStore.getState().setAuth(token, refreshToken, user)
      }
    } catch {
      // 损坏的会话不能继续使用；统一清理，后续由登录页重新认证。
      current.clearAuth()
    }
  })
}


