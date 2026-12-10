/** 个人收件箱状态：用户隔离、10条增量读取、展示后已读及过期异步结果丢弃。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  getSiteMessageDetail, getSiteMessageNotices, getUnreadSiteMessages, markSiteMessageRead,
  type SiteMessageDetail, type SiteMessageNotice,
} from '@/api/siteMessageNotifications'
import { useAuthStore } from '@/store/authStore'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage } from '@/utils/apiError'

interface ListRequest { controller: AbortController; confirmedReadIds: Set<string> }
interface DetailRequest { controller: AbortController; id: string; confirmedRead: boolean }

/** 返回收件箱展示与操作状态；不依赖管理员身份，个人请求只读取本人的通知。 */
export function useSiteMessageInbox() {
  const { user, token, _hasHydrated, isAuthenticated } = useAuthStore()
  const { addToast } = useUIStore()
  const userId = user?.user_id
  const enabled = _hasHydrated && isAuthenticated && Boolean(token) && userId !== undefined
  const mounted = useRef(false)
  const statusRequest = useRef<AbortController | null>(null)
  const listRequest = useRef<ListRequest | null>(null)
  const detailRequest = useRef<DetailRequest | null>(null)
  const readRequests = useRef(new Map<string, AbortController>())
  const selectedId = useRef<string | null>(null)
  const lastStatusError = useRef('')
  const [open, setOpen] = useState(false)
  const [unreadCount, setUnreadCount] = useState(0)
  const [statusError, setStatusError] = useState('')
  const [items, setItems] = useState<SiteMessageNotice[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [hasMore, setHasMore] = useState(false)
  const [listLoading, setListLoading] = useState(false)
  const [listError, setListError] = useState('')
  const [detailOpen, setDetailOpen] = useState(false)
  const [detail, setDetail] = useState<SiteMessageDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [readLoading, setReadLoading] = useState(false)
  const [readError, setReadError] = useState('')

  /** 回调读取最新认证状态，令牌刷新保留操作，登出或换账号立即停止旧反馈。 */
  const isCurrent = useCallback(() => {
    const auth = useAuthStore.getState()
    return mounted.current && enabled && auth._hasHydrated && auth.isAuthenticated
      && Boolean(auth.token) && auth.user?.user_id === userId
  }, [enabled, userId])

  /** 查询真实未读数量；重叠请求拒绝，连续同类故障仅提示一次并保留错误状态。 */
  const refreshUnread = useCallback(() => {
    if (!isCurrent() || statusRequest.current) return
    const controller = new AbortController()
    statusRequest.current = controller
    getUnreadSiteMessages(controller.signal).then((response) => {
      if (!isCurrent() || controller.signal.aborted) return
      if (!response.success || !response.data) throw new Error(response.message || '未读站内信查询失败')
      setUnreadCount(response.data.unread_count)
      setStatusError('')
      lastStatusError.current = ''
    }).catch((reason: unknown) => {
      if (!isCurrent() || controller.signal.aborted) return
      const message = getApiErrorMessage(reason, '未读站内信查询失败')
      setStatusError(message)
      if (lastStatusError.current !== message) addToast({ type: 'error', message })
      lastStatusError.current = message
    }).finally(() => {
      if (statusRequest.current === controller) statusRequest.current = null
    })
  }, [addToast, isCurrent])

  useEffect(() => {
    mounted.current = true
    const reset = () => {
      setOpen(false); setUnreadCount(0); setStatusError(''); setItems([]); setCursor(null); setHasMore(false)
      setDetailOpen(false); setDetail(null); setListLoading(false); setDetailLoading(false); setReadLoading(false)
      setListError(''); setDetailError(''); setReadError(''); lastStatusError.current = ''
    }
    const activeReads = readRequests.current
    reset()
    refreshUnread()
    // 首次、重新聚焦及每30秒校验未读数；后台隐藏时不轮询，不创建独立常驻服务。
    const onFocus = () => { if (!document.hidden) refreshUnread() }
    const timer = window.setInterval(onFocus, 30000)
    window.addEventListener('focus', onFocus)
    return () => {
      mounted.current = false
      window.clearInterval(timer)
      window.removeEventListener('focus', onFocus)
      statusRequest.current?.abort(); listRequest.current?.controller.abort(); detailRequest.current?.controller.abort()
      statusRequest.current = null; listRequest.current = null; detailRequest.current = null
      for (const controller of activeReads.values()) controller.abort()
      activeReads.clear(); selectedId.current = null
    }
  }, [refreshUnread])

  /** 读取下一批或从最新重新加载；游标只在实际成功响应后推进。 */
  const loadList = (more = false) => {
    if (!isCurrent() || (more && (!hasMore || !cursor || listRequest.current))) return
    listRequest.current?.controller.abort()
    const controller = new AbortController()
    const request: ListRequest = { controller, confirmedReadIds: new Set() }
    listRequest.current = request
    setListLoading(true); setListError('')
    if (!more) { setItems([]); setCursor(null); setHasMore(false) }
    getSiteMessageNotices(more ? cursor : null, controller.signal).then((response) => {
      if (!isCurrent() || controller.signal.aborted) return
      if (!response.success || !response.data) throw new Error(response.message || '站内信列表加载失败')
      const data = response.data
      // 本次查询发出后已确认的阅读，不能被查询返回的旧快照撤销。
      const received = data.items.map((item) => request.confirmedReadIds.has(item.id) ? { ...item, is_read: true } : item)
      setItems((current) => {
        if (!more) return received
        const known = new Set(current.map((item) => item.id))
        return [...current, ...received.filter((item) => !known.has(item.id))]
      })
      setCursor(data.next_cursor); setHasMore(data.has_more)
    }).catch((reason: unknown) => {
      if (!isCurrent() || controller.signal.aborted) return
      const message = getApiErrorMessage(reason, '站内信列表加载失败')
      setListError(message); addToast({ type: 'error', message })
    }).finally(() => {
      if (listRequest.current !== request) return
      listRequest.current = null
      if (isCurrent()) setListLoading(false)
    })
  }

  /** 关闭下拉框并取消本次读取，下次打开从最新一页加载。 */
  const closeList = () => {
    listRequest.current?.controller.abort()
    listRequest.current = null
    setOpen(false); setListLoading(false)
  }

  /** 打开指定通知详情；切换或关闭时中止旧读取，失败时不设置已读。 */
  const showDetail = (id: string) => {
    if (!isCurrent()) return
    detailRequest.current?.controller.abort()
    const controller = new AbortController()
    const request: DetailRequest = { controller, id, confirmedRead: false }
    detailRequest.current = request; selectedId.current = id
    closeList(); setDetailOpen(true); setDetail(null); setDetailError(''); setReadError(''); setDetailLoading(true)
    setReadLoading(readRequests.current.has(id))
    getSiteMessageDetail(id, controller.signal).then((response) => {
      if (!isCurrent() || controller.signal.aborted || selectedId.current !== id) return
      if (!response.success || !response.data) throw new Error(response.message || '站内信详情加载失败')
      setDetail(request.confirmedRead ? { ...response.data, is_read: true } : response.data)
    }).catch((reason: unknown) => {
      if (!isCurrent() || controller.signal.aborted || selectedId.current !== id) return
      const message = getApiErrorMessage(reason, '站内信详情加载失败')
      setDetailError(message); addToast({ type: 'error', message })
    }).finally(() => {
      if (detailRequest.current !== request) return
      detailRequest.current = null
      if (isCurrent()) setDetailLoading(false)
    })
  }

  /** 详情渲染后确认已读；各消息独立处理，同一条同时只发送一次。 */
  const confirmRead = useCallback((id: string) => {
    const activeReads = readRequests.current
    if (!isCurrent() || activeReads.has(id) || selectedId.current !== id) return
    const controller = new AbortController()
    activeReads.set(id, controller); setReadLoading(true); setReadError('')
    const isCurrentRead = () => isCurrent() && !controller.signal.aborted && activeReads.get(id) === controller
    markSiteMessageRead(id, controller.signal).then((response) => {
      if (!isCurrentRead()) return
      if (!response.success) throw new Error(response.message || '已读状态保存失败')
      listRequest.current?.confirmedReadIds.add(id)
      const pendingDetail = detailRequest.current
      if (pendingDetail?.id === id) pendingDetail.confirmedRead = true
      setItems((current) => current.map((item) => item.id === id ? { ...item, is_read: true } : item))
      setDetail((current) => current?.id === id ? { ...current, is_read: true } : current)
      // 已读后强制重新取全量未读数，不能仅根据已加载的10条推算红点。
      statusRequest.current?.abort(); statusRequest.current = null; refreshUnread()
    }).catch((reason: unknown) => {
      if (!isCurrentRead() || selectedId.current !== id) return
      const message = getApiErrorMessage(reason, '已读状态保存失败')
      setReadError(message)
      addToast({ type: 'error', message })
    }).finally(() => {
      if (activeReads.get(id) !== controller) return
      activeReads.delete(id)
      if (isCurrent() && selectedId.current === id) setReadLoading(false)
    })
  }, [addToast, isCurrent, refreshUnread])

  useEffect(() => {
    if (detailOpen && detail && !detailLoading && !readLoading && !readError && !detail.is_read) confirmRead(detail.id)
  }, [detailOpen, detail, detailLoading, readLoading, readError, confirmRead])

  return {
    open, unreadCount, statusError, items, hasMore, listLoading, listError, loadList,
    toggle: () => { if (open) closeList(); else { setOpen(true); loadList(); refreshUnread() } },
    closeList, showDetail, detailOpen, detail, detailLoading, detailError, readLoading, readError,
    retryDetail: () => { if (selectedId.current) showDetail(selectedId.current) },
    retryRead: () => { if (detail) confirmRead(detail.id) },
    closeDetail: () => {
      detailRequest.current?.controller.abort(); detailRequest.current = null; selectedId.current = null
      setDetailOpen(false); setDetail(null); setDetailLoading(false); setDetailError(''); setReadLoading(false); setReadError('')
    },
  }
}
