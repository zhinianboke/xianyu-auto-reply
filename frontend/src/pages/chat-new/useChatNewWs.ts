/**
 * 在线聊天 WebSocket Hook
 *
 * 管理与后端的多账号 WebSocket 连接，接收 IM 实时推送消息并更新到前端状态。
 * 每个已连接账号维护一条独立的 WebSocket，支持自动重连和心跳保活。
 */
import { useEffect, useRef, useCallback } from 'react'
import { createChatNewWebSocket, type WsPushMessage, type ChatMessage } from '@/api/chatNew'

/** 心跳间隔（毫秒） */
const HEARTBEAT_INTERVAL = 20000
/** 重连延迟（毫秒） */
const RECONNECT_DELAY = 3000
/** 连续离线时的重试间隔上限（毫秒） */
const MAX_RECONNECT_DELAY = 30000
/** 应用心跳超时与上游 IM 恢复等待上限，不能用聊天消息静默作为断线判据。 */
const HEARTBEAT_TIMEOUT = 60000
const SUBSCRIPTION_TIMEOUT = 100000

/** 单个账号的 WebSocket 连接状态 */
interface WsConnection {
  ws: WebSocket
  heartbeat: ReturnType<typeof setInterval> | null
  reconnect: ReturnType<typeof setTimeout> | null
  deadline: ReturnType<typeof setTimeout> | null
  lastActive: number
  confirmed: boolean
  ended: boolean
  closed: boolean
}

interface UseChatNewWsOptions {
  /** 所有已连接的账号ID列表，每个都会建立独立的 WebSocket 连接 */
  accountIds: string[]
  /** 收到新消息时的回调（包含来源账号ID） */
  onNewMessage: (accountId: string, cid: string, msg: ChatMessage) => void
  /** WebSocket 连接成功时的回调（包含首次建连和重连） */
  onConnected?: (accountId: string, isReconnect: boolean) => void
  /** WebSocket 断连时的回调 */
  onDisconnect?: (accountId: string, closeCode?: number) => void
}

/**
 * 在线聊天(新) 多账号 WebSocket 连接 Hook
 *
 * 根据 accountIds 列表自动管理每个账号的 WebSocket 连接。
 * 新增账号自动建连，移除的账号自动断开，已有账号保持不变。
 */
export function useChatNewWs({ accountIds, onNewMessage, onConnected, onDisconnect }: UseChatNewWsOptions) {
  const connectionsRef = useRef<Map<string, WsConnection>>(new Map())
  const onNewMessageRef = useRef(onNewMessage)
  const onConnectedRef = useRef(onConnected)
  const onDisconnectRef = useRef(onDisconnect)

  // 保持回调引用最新
  useEffect(() => { onNewMessageRef.current = onNewMessage }, [onNewMessage])
  useEffect(() => { onConnectedRef.current = onConnected }, [onConnected])
  useEffect(() => { onDisconnectRef.current = onDisconnect }, [onDisconnect])

  /** 清理单个账号的连接 */
  const cleanupAccount = useCallback((aid: string) => {
    const conn = connectionsRef.current.get(aid)
    if (!conn) return
    conn.closed = true
    if (conn.heartbeat) clearInterval(conn.heartbeat)
    if (conn.reconnect) clearTimeout(conn.reconnect)
    if (conn.deadline) clearTimeout(conn.deadline)
    conn.ws.onopen = null
    conn.ws.onmessage = null
    conn.ws.onerror = null
    conn.ws.onclose = null
    if (conn.ws.readyState === WebSocket.OPEN || conn.ws.readyState === WebSocket.CONNECTING) {
      conn.ws.close()
    }
    connectionsRef.current.delete(aid)
  }, [])

  /** 为指定账号建立 WebSocket 连接 */
  const connectAccount = useCallback((aid: string, isReconnect = false, retryAttempt = 0) => {
    cleanupAccount(aid)

    const ws = createChatNewWebSocket(aid)
    const conn: WsConnection = { ws, heartbeat: null, reconnect: null, deadline: null,
      lastActive: Date.now(), confirmed: false, ended: false, closed: false }
    connectionsRef.current.set(aid, conn)

    // 超时主动进入重连，不依赖半开 TCP 连接迟迟不返回的浏览器 close 事件。
    const finish = (code: number) => {
      if (conn.closed || conn.ended || connectionsRef.current.get(aid) !== conn) return
      conn.ended = true
      if (conn.heartbeat) clearInterval(conn.heartbeat)
      if (conn.deadline) clearTimeout(conn.deadline)
      conn.heartbeat = null
      conn.deadline = null
      onDisconnectRef.current?.(aid, code)
      if (code === 4401 || code === 4403 || code === 4405) {
        conn.closed = true
        return
      }
      const retryDelay = Math.min(RECONNECT_DELAY * 2 ** retryAttempt, MAX_RECONNECT_DELAY)
      conn.reconnect = setTimeout(() => {
        if (!conn.closed) connectAccount(aid, true, Math.min(retryAttempt + 1, 4))
      }, retryDelay)
    }
    const expire = () => {
      finish(1006)
      if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) ws.close()
    }
    conn.deadline = setTimeout(expire, SUBSCRIPTION_TIMEOUT)

    ws.onopen = () => {
      if (conn.ended || conn.closed) return
      conn.lastActive = Date.now()
      conn.heartbeat = setInterval(() => {
        if (conn.ended || conn.closed) return
        if (conn.confirmed && Date.now() - conn.lastActive >= HEARTBEAT_TIMEOUT) {
          expire()
          return
        }
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: 'ping' }))
        }
      }, HEARTBEAT_INTERVAL)
    }

    ws.onmessage = (event) => {
      if (conn.ended || conn.closed) return
      try {
        const data: WsPushMessage = JSON.parse(event.data)
        conn.lastActive = Date.now()
        if (data.event === 'new_message' && data.cid && data.message) {
          onNewMessageRef.current(aid, data.cid, data.message)
        } else if (data.event === 'connected') {
          // 只有 IM 订阅确认成功才重置退避；握手成功后仍可能收到 4404。
          retryAttempt = 0
          conn.confirmed = true
          if (conn.deadline) clearTimeout(conn.deadline)
          conn.deadline = null
          onConnectedRef.current?.(aid, isReconnect)
        }
      } catch {
        // 解析失败，忽略
      }
    }

    // error 不携带关闭码，先等 close，避免把随后到达的鉴权拒绝误判成可重试断线。
    ws.onerror = () => {
      if (!conn.ended && !conn.closed && !conn.deadline) {
        conn.deadline = setTimeout(expire, HEARTBEAT_TIMEOUT)
      }
    }
    ws.onclose = (event) => finish(event.code)
  }, [cleanupAccount])

  // 休眠/网络恢复时探测半开连接，不必刷新整个页面。
  useEffect(() => {
    const resume = () => {
      if (document.visibilityState === 'hidden') return
      for (const [aid, conn] of connectionsRef.current) {
        if (conn.closed) continue
        if (conn.ended || (conn.confirmed && Date.now() - conn.lastActive >= HEARTBEAT_TIMEOUT)) {
          if (!conn.ended) onDisconnectRef.current?.(aid)
          connectAccount(aid, true)
        } else if (conn.ws.readyState === WebSocket.OPEN) {
          conn.ws.send(JSON.stringify({ type: 'ping' }))
        }
      }
    }
    window.addEventListener('online', resume)
    document.addEventListener('visibilitychange', resume)
    return () => {
      window.removeEventListener('online', resume)
      document.removeEventListener('visibilitychange', resume)
    }
  }, [connectAccount])

  // 根据 accountIds 变化增量管理连接（只增减差异，不断开已有连接）
  const accountIdsKey = accountIds.join(',')
  useEffect(() => {
    const currentIds = new Set(accountIds)
    const existingIds = new Set(connectionsRef.current.keys())

    // 新增的账号 → 建连
    for (const aid of currentIds) {
      if (!existingIds.has(aid)) {
        connectAccount(aid)
      }
    }
    // 移除的账号 → 断开
    for (const aid of existingIds) {
      if (!currentIds.has(aid)) {
        cleanupAccount(aid)
      }
    }
  }, [accountIdsKey]) // eslint-disable-line react-hooks/exhaustive-deps

  // 组件卸载时清理所有连接
  useEffect(() => {
    const connections = connectionsRef.current
    return () => {
      for (const aid of Array.from(connections.keys())) {
        cleanupAccount(aid)
      }
    }
  }, [cleanupAccount])
}
