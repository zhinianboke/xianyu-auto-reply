/** 前端独立存活检查和公开服务代理，统一传递真实客户端 IP。 */
import type { Plugin, ProxyOptions } from 'vite'
import type { IncomingMessage, ServerResponse } from 'http'

const publicServicePrefix = '/api/v1/public/'
const publicServiceTimeout = 25000
const restartPath = /^\/api\/v1\/public\/restart(?:\/[A-Za-z0-9_-]+)?\/?$/

export const frontendHealthBody = JSON.stringify({
  success: true, code: 200, message: '前端服务已启动', data: { status: 'running' },
})

/** 直接响应前端存活检查，其他请求交给 Vite。 */
function frontendHealth(req: IncomingMessage, res: ServerResponse, next: () => void) {
  const separator = req.url?.indexOf('?') ?? -1
  let pathname = separator < 0 ? req.url : req.url?.slice(0, separator)
  if (pathname?.includes('%')) {
    try {
      const decoded = decodeURIComponent(pathname)
      if (decoded === '/api/v1/public/status' || decoded === '/api/v1/public/status/' || restartPath.test(decoded)) {
        // 先规范化公开接口路径，确保编码路径也进入覆盖真实 IP 的专用代理。
        req.url = decoded + (separator < 0 ? '' : req.url!.slice(separator))
        pathname = decoded
      }
    } catch {
      // 非法编码保留原路径，由代理或后端判断；可识别的公开前缀仍覆盖来源头。
    }
  }
  if (pathname?.startsWith(publicServicePrefix)) {
    // 在代理构造上游请求前覆盖来源头，避免某些请求不触发 proxyReq 回调。
    const clientIp = req.socket.remoteAddress || ''
    req.headers['x-forwarded-for'] = clientIp
    req.headers['x-real-ip'] = clientIp
  }
  if (pathname !== '/frontend-health') return next()
  res.statusCode = 200
  res.setHeader('Content-Type', 'application/json; charset=utf-8')
  res.setHeader('Cache-Control', 'no-store')
  res.end(frontendHealthBody)
}

/** 为开发及预览环境挂载独立前端存活检查和公开接口路径规范化。 */
export function frontendHealthPlugin(): Plugin {
  return {
    name: 'frontend-health',
    configureServer(server) { server.middlewares.use(frontendHealth) },
    configurePreviewServer(server) { server.middlewares.use(frontendHealth) },
  }
}

/** 在尚未发送响应时返回统一的代理故障，避免重复写入响应。 */
function sendStatusUnavailable(response: ServerResponse, request: IncomingMessage) {
  if (response.headersSent || response.writableEnded || response.destroyed) return
  response.statusCode = 200
  response.setHeader('Content-Type', 'application/json; charset=utf-8')
  response.setHeader('Cache-Control', 'no-store')
  const pathname = request.url?.split('?', 1)[0] || ''
  const restarting = pathname === `${publicServicePrefix}restart` || pathname.startsWith(`${publicServicePrefix}restart/`)
  response.end(JSON.stringify({
    success: false, code: 50303,
    message: restarting ? '服务重启响应未确认，请查询服务状态' : '状态查询服务暂不可用，请稍后重试',
    data: null,
  }))
}

/** 公开服务使用前端反向代理，覆盖转发 IP，失败时返回对应操作的中文错误。 */
export function publicStatusProxy(target: string): ProxyOptions {
  return {
    target, changeOrigin: true, proxyTimeout: publicServiceTimeout, timeout: publicServiceTimeout,
    selfHandleResponse: true,
    configure(proxy) {
      proxy.on('error', (_error, req, response) => {
        if (response && 'setHeader' in response) sendStatusUnavailable(response, req)
      })
      proxy.on('proxyRes', (upstream, req, response) => {
        const chunks: Buffer[] = []
        const fail = () => {
          sendStatusUnavailable(response, req)
          upstream.destroy()
        }
        upstream.on('error', fail)
        upstream.on('aborted', fail)
        upstream.setTimeout(publicServiceTimeout, fail)
        upstream.on('data', (chunk: Buffer) => chunks.push(chunk))
        upstream.on('end', () => {
          if (response.headersSent || response.writableEnded || response.destroyed) return
          const status = upstream.statusCode || 502
          if (!upstream.complete || status >= 500 || (status >= 300 && status < 400)) {
            sendStatusUnavailable(response, req)
            return
          }
          // 完整读取后再发送，避免中途断开时返回半截 JSON 或重复响应。
          const body = Buffer.concat(chunks)
          response.statusCode = status
          const excluded = new Set(['connection', 'transfer-encoding', 'keep-alive', 'trailer', 'upgrade'])
          for (const [header, value] of Object.entries(upstream.headers)) {
            if (value !== undefined && !excluded.has(header)) response.setHeader(header, value)
          }
          response.setHeader('Content-Length', body.length)
          response.end(body)
        })
      })
    },
  }
}
