import axios, { AxiosError, AxiosInstance, AxiosRequestConfig, AxiosResponse, InternalAxiosRequestConfig } from 'axios'
import { useAuthStore } from '@/store/authStore'
import { ApiBusinessError } from './apiError'
import { isSameLoginSession } from './authSession'
import { BACKEND_BASE_URL, backendApiUrl } from './backendAddress'

export type ApiRequestConfig = AxiosRequestConfig & { skipAuthRefresh?: boolean; expectedAuthRevision?: number }
type RetriableRequestConfig = InternalAxiosRequestConfig & {
  _retry?: boolean
  _authRevision?: number
  _sentAccessToken?: string
  skipAuthRefresh?: boolean
  expectedAuthRevision?: number
}

interface StandardApiErrorResponse {
  success?: boolean
  code?: number
  message?: string
}

const REQUEST_TIMEOUT = 90000

// 创建 axios 实例
const request: AxiosInstance = axios.create({
  baseURL: BACKEND_BASE_URL,
  timeout: REQUEST_TIMEOUT,
  headers: {
    'Content-Type': 'application/json',
  },
})

// 同一会话的并发请求共享刷新；换账号后不等待或误接收旧会话的刷新结果。
const refreshTasks = new Map<number, { refreshToken: string; promise: Promise<string> }>()

/** 刷新响应只能更新仍持有原凭证的当前会话。 */
function ownsCredentials(revision: number, token: string | null, refreshToken: string | null): boolean {
  const current = useAuthStore.getState()
  return current.authRevision === revision && current.isAuthenticated && !current.isLoggingOut
    && current.token === token && current.refreshToken === refreshToken
    && localStorage.getItem('auth_token') === token && localStorage.getItem('refresh_token') === refreshToken
}

/** 绑定关键请求：其他标签页写入的凭证尚未同步到内存时，拒绝借用。 */
function requireBoundAuth(expectedRevision?: number): { token: string; refreshToken: string } | undefined {
  if (expectedRevision === undefined) return
  const current = useAuthStore.getState()
  if (current.authRevision !== expectedRevision || !current.isAuthenticated || current.isLoggingOut
    || !current.token || localStorage.getItem('auth_token') !== current.token
    || !current.refreshToken || localStorage.getItem('refresh_token') !== current.refreshToken) {
    throw new Error('登录状态已变更，请在当前账号下重试')
  }
  return { token: current.token, refreshToken: current.refreshToken }
}

/** 判断后端统一响应体是否表示认证失败。 */
const isUnauthorizedBusinessResponse = (data: unknown): boolean => {
  if (!data || typeof data !== 'object') return false
  const response = data as StandardApiErrorResponse
  return response.success === false && response.code === 401
}

/** 读取 Blob 下载响应中的 JSON 业务错误，供鉴权刷新逻辑识别。 */
const getBusinessResponseData = async (response: AxiosResponse): Promise<unknown> => {
  const contentType = String(response.headers['content-type'] || '')
  if (
    typeof Blob !== 'undefined' &&
    response.data instanceof Blob &&
    contentType.includes('application/json')
  ) {
    const text = await response.data.text()
    return text ? JSON.parse(text) : undefined
  }
  return response.data
}

/** 从统一响应中提取面向用户的认证失败提示。 */
const createAuthenticationError = (data?: unknown, fallbackCode?: number): ApiBusinessError => {
  let code = fallbackCode
  if (data && typeof data === 'object') {
    const response = data as StandardApiErrorResponse
    code = response.code ?? code
    if (response.message) return new ApiBusinessError(response.message, code)
  }
  const message = code === 401 ? '登录状态已过期，请重新登录' : '未能确认登录状态，请稍后重试'
  return new ApiBusinessError(message, code)
}

/** 用刷新令牌获取新的访问令牌；并发请求共用同一次刷新。 */
const refreshAccessToken = async (expectedRevision?: number): Promise<string> => {
  const bound = requireBoundAuth(expectedRevision)
  const initialAuth = useAuthStore.getState()
  if (initialAuth.isLoggingOut) throw new Error('正在退出登录，请稍候')

  const accessToken = bound?.token ?? localStorage.getItem('auth_token')
  const refreshToken = bound?.refreshToken ?? localStorage.getItem('refresh_token')
  if (!ownsCredentials(initialAuth.authRevision, accessToken, refreshToken)) {
    throw new Error('登录状态已变更，请在当前账号下重试')
  }
  if (!refreshToken) {
    const error = new Error('登录已过期，请重新登录')
    useAuthStore.getState().clearAuth()
    throw error
  }

  const existing = refreshTasks.get(initialAuth.authRevision)
  if (existing?.refreshToken === refreshToken) return existing.promise

  // 另一标签页可能先刷新成功；仅复用当前仍有效的同会话凭证，不覆盖它。
  const currentSessionToken = (): string | null => {
    const current = useAuthStore.getState()
    return current.token && current.refreshToken && (current.token !== accessToken || current.refreshToken !== refreshToken)
      && ownsCredentials(initialAuth.authRevision, current.token, current.refreshToken)
      && isSameLoginSession(accessToken || refreshToken, current.token) ? current.token : null
  }

  const runRefresh = async (): Promise<string> => {
    try {
      // 刷新接口使用独立 axios 调用，避免再次进入本实例的鉴权拦截器。
      const response = await axios.post(backendApiUrl('/api/v1/auth/refresh'), {}, {
        timeout: REQUEST_TIMEOUT,
        headers: { Authorization: `Bearer ${refreshToken}` },
      })
      const data = response.data
      if (!data?.success || !data.token || !data.refresh_token) {
        throw createAuthenticationError(data)
      }

      if (!ownsCredentials(initialAuth.authRevision, accessToken, refreshToken)) {
        const token = currentSessionToken()
        if (token) return token
        throw new Error('登录状态已变更，请重新登录')
      }
      const authStore = useAuthStore.getState()
      authStore.updateTokens(data.token, data.refresh_token)
      if (data.user_id && data.username !== undefined && data.is_admin !== undefined) {
        authStore.updateUser({
          user_id: data.user_id,
          username: data.username,
          is_admin: data.is_admin,
          account_limit: data.account_limit,
        })
      }
      return data.token
    } catch (reason) {
      const token = currentSessionToken()
      if (token) return token
      const error = reason instanceof Error
        ? reason
        : new Error('登录已过期，请重新登录')
      const code = reason instanceof ApiBusinessError ? reason.code
        : axios.isAxiosError(reason) ? reason.response?.status : undefined
      // 网络故障、服务器故障和结果不明确都不代表刷新令牌失效。
      if ((code === 401 || code === 403) && ownsCredentials(initialAuth.authRevision, accessToken, refreshToken)) {
        useAuthStore.getState().clearAuth()
      }
      throw error
    }
  }

  const promise = runRefresh().finally(() => {
    if (refreshTasks.get(initialAuth.authRevision)?.promise === promise) {
      refreshTasks.delete(initialAuth.authRevision)
    }
  })
  refreshTasks.set(initialAuth.authRevision, { refreshToken, promise })
  return promise
}

/** 取消单个等待者，不中断同一会话其他请求共用的刷新。 */
const waitForRefresh = async (refresh: Promise<string>, signal?: RetriableRequestConfig['signal']): Promise<string> => {
  if (!signal?.addEventListener || !signal.removeEventListener) return refresh
  let abort: (() => void) | undefined
  const cancelled = new Promise<never>((_, reject) => {
    abort = () => reject(new axios.CanceledError())
    signal.addEventListener?.('abort', abort, { once: true })
    if (signal.aborted) abort()
  })
  try {
    return await Promise.race([refresh, cancelled])
  } finally {
    if (abort) signal.removeEventListener('abort', abort)
  }
}

/** 统一处理 HTTP 401 与项目统一响应体中的 code=401。 */
const retryAfterTokenRefresh = async (
  originalRequest: RetriableRequestConfig,
  failureData?: unknown,
): Promise<AxiosResponse> => {
  if (originalRequest.signal?.aborted) throw new axios.CanceledError()
  requireBoundAuth(originalRequest.expectedAuthRevision)
  const current = useAuthStore.getState()
  if (current.isLoggingOut || (originalRequest._authRevision !== undefined
    && originalRequest._authRevision !== current.authRevision)) {
    throw new Error('登录状态已变更，请重新登录')
  }
  if (originalRequest._retry || originalRequest.url?.includes('/auth/refresh')) {
    const error = createAuthenticationError(failureData, 401)
    if (originalRequest._sentAccessToken && originalRequest._sentAccessToken === current.token
      && ownsCredentials(current.authRevision, current.token, current.refreshToken)) {
      useAuthStore.getState().clearAuth()
    }
    throw error
  }

  originalRequest._retry = true
  // 同会话已刷新则直接用新令牌重放一次，避免迟到的 401 再触发刷新。
  const updatedToken = originalRequest._sentAccessToken !== undefined && originalRequest._sentAccessToken !== current.token
    && ownsCredentials(current.authRevision, current.token, current.refreshToken) ? current.token : null
  const token = updatedToken ?? await waitForRefresh(
    refreshAccessToken(originalRequest.expectedAuthRevision), originalRequest.signal,
  )
  if (originalRequest.signal?.aborted) throw new axios.CanceledError()
  requireBoundAuth(originalRequest.expectedAuthRevision)
  const refreshedAuth = useAuthStore.getState()
  if (refreshedAuth.isLoggingOut || refreshedAuth.authRevision !== current.authRevision
    || localStorage.getItem('auth_token') !== token) {
    throw new Error('登录状态已变更，请重新登录')
  }
  if (originalRequest.headers) {
    originalRequest.headers.Authorization = `Bearer ${token}`
  }
  return request(originalRequest)
}

// 请求拦截器
request.interceptors.request.use(
  (config) => {
    const original = config as RetriableRequestConfig
    const bound = requireBoundAuth(original.expectedAuthRevision)
    original._authRevision ??= useAuthStore.getState().authRevision
    if (!original.skipAuthRefresh && original._authRevision !== useAuthStore.getState().authRevision) {
      throw new Error('登录状态已变更，请重新登录')
    }
    if (original._retry && (useAuthStore.getState().isLoggingOut
      || config.headers.get('Authorization') !== `Bearer ${localStorage.getItem('auth_token')}`)) {
      throw new Error('登录状态已变更，请重新登录')
    }
    const token = bound?.token ?? localStorage.getItem('auth_token')
    if (token && (bound || !config.headers.get('Authorization'))) {
      config.headers.Authorization = `Bearer ${token}`
    }
    original._sentAccessToken = token && config.headers.get('Authorization') === 'Bearer ' + token ? token : undefined
    // FormData 需要让浏览器自动设置 multipart/form-data + boundary，不能强制指定 JSON
    if (config.data instanceof FormData) {
      delete config.headers['Content-Type']
    }
    return config
  },
  (error) => {
    return Promise.reject(error)
  }
)

// 响应拦截器
request.interceptors.response.use(
  async (response: AxiosResponse) => {
    // 后端按项目规范将鉴权异常也包装为 HTTP 200，因此需同时检查响应体 code。
    const businessData = await getBusinessResponseData(response)
    const original = response.config as RetriableRequestConfig
    requireBoundAuth(original.expectedAuthRevision)
    if (!original.skipAuthRefresh && isUnauthorizedBusinessResponse(businessData)) {
      return retryAfterTokenRefresh(original, businessData)
    }
    return response
  },
  async (error: AxiosError) => {
    const originalRequest = error.config as RetriableRequestConfig | undefined
    requireBoundAuth(originalRequest?.expectedAuthRevision)
    if (error.response?.status === 401 && originalRequest && !originalRequest.skipAuthRefresh) {
      return retryAfterTokenRefresh(originalRequest, error.response.data)
    }
    return Promise.reject(error)
  }
)

// 封装 GET 请求
export const get = async <T = unknown>(
  url: string,
  config?: ApiRequestConfig
): Promise<T> => {
  const response = await request.get<T>(url, config)
  return response.data
}

// 封装 POST 请求
export const post = async <T = unknown>(
  url: string,
  data?: unknown,
  config?: ApiRequestConfig
): Promise<T> => {
  const response = await request.post<T>(url, data, config)
  return response.data
}

// 封装 PUT 请求
export const put = async <T = unknown>(
  url: string,
  data?: unknown,
  config?: AxiosRequestConfig
): Promise<T> => {
  const response = await request.put<T>(url, data, config)
  return response.data
}

// 封装 DELETE 请求
export const del = async <T = unknown>(
  url: string,
  config?: AxiosRequestConfig
): Promise<T> => {
  const response = await request.delete<T>(url, config)
  return response.data
}

// 封装 PATCH 请求
export const patch = async <T = unknown>(
  url: string,
  data?: unknown,
  config?: AxiosRequestConfig
): Promise<T> => {
  const response = await request.patch<T>(url, data, config)
  return response.data
}

// 复用 utils/apiError.ts 的实现，保留 re-export 以兼容 `import { getApiErrorMessage } from '@/utils/request'` 的旧调用点
export { getApiErrorMessage } from './apiError'

export default request
