import { isTauri } from '@tauri-apps/api/core'

// 桌面服务固定监听环回地址，和安装包的 CSP 一致；网页继续使用原有同源代理。
export const BACKEND_BASE_URL = isTauri() ? 'http://127.0.0.1:8089' : ''

/** 构造后端 API 路径，供原生 fetch 及独立请求使用。 */
export function backendApiUrl(path: string): string {
  return `${BACKEND_BASE_URL}${path}`
}

/** 桌面端将本地静态资源指向后端；绝对地址及浏览器预览地址保持原样。 */
export function backendMediaUrl(path: string): string {
  return BACKEND_BASE_URL && /^\/?static\//.test(path)
    ? `${BACKEND_BASE_URL}/${path.replace(/^\//, '')}`
    : path
}

/** 桌面与浏览器的聊天连接均由 Backend-Web 提供。 */
export function backendWebSocketOrigin(): string {
  const backend = new URL(BACKEND_BASE_URL || window.location.origin)
  const protocol = backend.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${protocol}//${backend.host}`
}
