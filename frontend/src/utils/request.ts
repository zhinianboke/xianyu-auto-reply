import axios, { AxiosError, AxiosInstance, AxiosRequestConfig, AxiosResponse, InternalAxiosRequestConfig } from 'axios'
import { useAuthStore } from '@/store/authStore'

export type ApiRequestConfig = AxiosRequestConfig & { skipAuthRefresh?: boolean }
type RetriableRequestConfig = InternalAxiosRequestConfig & {
  _retry?: boolean
  _authRevision?: number
  skipAuthRefresh?: boolean
}

interface StandardApiErrorResponse {
  success?: boolean
  code?: number
  message?: string
}

const REQUEST_TIMEOUT = 90000

// 创建 axios 实例
const request: AxiosInstance = axios.create({
  baseURL: '',
  timeout: REQUEST_TIMEOUT,
  headers: {
    'Content-Type': 'application/json',
  },
})

// 同一会话的并发请求共享刷新；换账号后不等待或误接收旧会话的刷新结果。
const refreshTasks = new Map<number, { refreshToken: string; promise: Promise<string> }>()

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
const createAuthenticationError = (data?: unknown): Error => {
  if (data && typeof data === 'object') {
    const response = data as StandardApiErrorResponse
    if (response.code === 401) return new Error('登录状态已过期，请重新登录')
    const message = response.message
    if (message) return new Error(message)
  }
  return new Error('登录状态已失效，请重新登录')
}

/** 用刷新令牌获取新的访问令牌；并发请求共用同一次刷新。 */
const refreshAccessToken = async (): Promise<string> => {
  const initialAuth = useAuthStore.getState()
  if (initialAuth.isLoggingOut) throw new Error('正在退出登录，请稍候')

  const refreshToken = localStorage.getItem('refresh_token')
  if (!refreshToken) {
    const error = new Error('登录已过期，请重新登录')
    useAuthStore.getState().clearAuth()
    throw error
  }

  const existing = refreshTasks.get(initialAuth.authRevision)
  if (existing?.refreshToken === refreshToken) return existing.promise

  const runRefresh = async (): Promise<string> => {
    try {
      // 刷新接口使用独立 axios 调用，避免再次进入本实例的鉴权拦截器。
      const response = await axios.post('/api/v1/auth/refresh', {}, {
        timeout: REQUEST_TIMEOUT,
        headers: { Authorization: `Bearer ${refreshToken}` },
      })
      const data = response.data
      if (!data?.success || !data.token || !data.refresh_token) {
        throw createAuthenticationError(data)
      }

      const authStore = useAuthStore.getState()
      if (authStore.authRevision !== initialAuth.authRevision || authStore.isLoggingOut
        || !authStore.isAuthenticated
        || localStorage.getItem('refresh_token') !== refreshToken) {
        throw new Error('登录状态已变更，请重新登录')
      }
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
      const error = reason instanceof Error
        ? reason
        : new Error('登录已过期，请重新登录')
      const current = useAuthStore.getState()
      if (current.authRevision === initialAuth.authRevision && !current.isLoggingOut) current.clearAuth()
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

/** 统一处理 HTTP 401 与项目统一响应体中的 code=401。 */
const retryAfterTokenRefresh = async (
  originalRequest: RetriableRequestConfig,
  failureData?: unknown,
): Promise<AxiosResponse> => {
  const current = useAuthStore.getState()
  if (current.isLoggingOut || (originalRequest._authRevision !== undefined
    && originalRequest._authRevision !== current.authRevision)) {
    throw new Error('登录状态已变更，请重新登录')
  }
  if (originalRequest._retry || originalRequest.url?.includes('/auth/refresh')) {
    const error = createAuthenticationError(failureData)
    useAuthStore.getState().clearAuth()
    throw error
  }

  originalRequest._retry = true
  const token = await refreshAccessToken()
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
    original._authRevision ??= useAuthStore.getState().authRevision
    if (!original.skipAuthRefresh && original._authRevision !== useAuthStore.getState().authRevision) {
      throw new Error('登录状态已变更，请重新登录')
    }
    if (original._retry && (useAuthStore.getState().isLoggingOut
      || config.headers.get('Authorization') !== `Bearer ${localStorage.getItem('auth_token')}`)) {
      throw new Error('登录状态已变更，请重新登录')
    }
    const token = localStorage.getItem('auth_token')
    if (token && !config.headers.get('Authorization')) {
      config.headers.Authorization = `Bearer ${token}`
    }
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
    if (!(response.config as RetriableRequestConfig).skipAuthRefresh && isUnauthorizedBusinessResponse(businessData)) {
      return retryAfterTokenRefresh(response.config as RetriableRequestConfig, businessData)
    }
    return response
  },
  async (error: AxiosError) => {
    const originalRequest = error.config as RetriableRequestConfig | undefined
    if (error.response?.status === 401 && originalRequest && !originalRequest.skipAuthRefresh) {
      return retryAfterTokenRefresh(originalRequest, error.response.data)
    }
    return Promise.reject(error)
  }
)

// 封装 GET 请求
export const get = async <T = unknown>(
  url: string,
  config?: AxiosRequestConfig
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
