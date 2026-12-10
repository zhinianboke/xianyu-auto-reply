/** 站内信模板列表与操作状态：真实分页、加载反馈、错误提示和读取取消。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  deleteSiteMessageTemplate, getSiteMessageTemplates, saveSiteMessageTemplate,
  type SiteMessageTemplate, type SiteMessageTemplateForm,
} from '@/api/siteMessageTemplates'
import { useAuthStore } from '@/store/authStore'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage } from '@/utils/apiError'

/** 返回模板分页、编辑/删除弹窗及操作方法；页面卸载后忽略过期读取结果。 */
export function useSiteMessageTemplates() {
  const { _hasHydrated, isAuthenticated, token, user } = useAuthStore()
  const { addToast } = useUIStore()
  const userId = user?.user_id
  const canLoad = _hasHydrated && isAuthenticated && Boolean(token) && Boolean(user?.is_admin)
  const mounted = useRef(false)
  const generation = useRef(0)
  const mutation = useRef<object | null>(null)
  const [items, setItems] = useState<SiteMessageTemplate[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [revision, setRevision] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState<SiteMessageTemplate | null>(null)
  const [deletingItem, setDeletingItem] = useState<SiteMessageTemplate | null>(null)
  const [saving, setSaving] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [mutationError, setMutationError] = useState('')

  /** 异步返回前核对真实登录身份，令牌正常刷新不丢弃当前编辑。 */
  const isCurrentSession = useCallback(() => {
    const current = useAuthStore.getState()
    return mounted.current && canLoad && current._hasHydrated && current.isAuthenticated
      && Boolean(current.token) && Boolean(current.user?.is_admin) && current.user?.user_id === userId
  }, [canLoad, userId])

  useEffect(() => {
    mounted.current = true
    generation.current += 1
    mutation.current = null
    setItems([])
    setTotal(0)
    setError('')
    setModalOpen(false)
    setEditing(null)
    setDeletingItem(null)
    setSaving(false)
    setDeleting(false)
    setMutationError('')
    return () => {
      mounted.current = false
      generation.current += 1
      mutation.current = null
    }
  }, [isCurrentSession])

  useEffect(() => {
    if (!isCurrentSession()) {
      setLoading(false)
      return
    }
    const controller = new AbortController()
    const requestGeneration = generation.current
    const isCurrentRequest = () => !controller.signal.aborted
      && requestGeneration === generation.current && isCurrentSession()
    setLoading(true)
    setError('')
    getSiteMessageTemplates(page, pageSize, controller.signal).then((result) => {
      if (!isCurrentRequest()) return
      if (!result.success || !result.data) {
        const message = result.message || '加载站内信模板失败'
        setError(message)
        addToast({ type: 'error', message })
        return
      }
      const maxPage = Math.max(1, Math.ceil(result.data.total / pageSize))
      if (page > maxPage) {
        setPage(maxPage)
        return
      }
      setItems(result.data.items)
      setTotal(result.data.total)
    }).catch((reason: unknown) => {
      if (!isCurrentRequest()) return
      const message = getApiErrorMessage(reason, '加载站内信模板失败')
      setError(message)
      addToast({ type: 'error', message })
    }).finally(() => {
      if (isCurrentRequest()) setLoading(false)
    })
    return () => controller.abort()
  }, [isCurrentSession, token, page, pageSize, revision, addToast])

  const reload = () => setRevision((value) => value + 1)

  /** 打开新建或修改界面；数据仅取当前真实模板，不展示数据库主键。 */
  const openEditor = (item: SiteMessageTemplate | null) => {
    if (!isCurrentSession() || mutation.current) return
    setMutationError('')
    setEditing(item)
    setModalOpen(true)
  }

  /** 打开删除确认，重置上一笔操作的错误。 */
  const openDelete = (item: SiteMessageTemplate) => {
    if (!isCurrentSession() || mutation.current) return
    setMutationError('')
    setDeletingItem(item)
  }

  /** 保留具体错误在当前对话框内，避免全局 Toast 被原生弹窗遮住。 */
  const showMutationError = (message: string) => {
    setMutationError(message)
    addToast({ type: 'error', message })
  }

  /** 同步锁定写入，保存和删除共用占用状态；卸载或换账号后忽略过期结果。 */
  const startMutation = (setBusy: (busy: boolean) => void) => {
    const operation = {}
    mutation.current = operation
    setMutationError('')
    setBusy(true)
    const isCurrent = () => mutation.current === operation && isCurrentSession()
    return {
      isCurrent,
      finish: () => {
        if (!isCurrent()) return
        mutation.current = null
        setBusy(false)
      },
    }
  }

  /** 保存后端结果，业务失败直接展示 message；失败时保留编辑内容。 */
  const save = (data: SiteMessageTemplateForm) => {
    if (!isCurrentSession() || mutation.current) return
    if (!data.title.trim() || !data.content.trim()) {
      showMutationError(!data.title.trim() ? '请输入模板标题' : '请输入模板正文')
      return
    }
    if (Array.from(data.title.trim()).length > 200 || Array.from(data.content).length > 2000) {
      showMutationError('标题最多200字，正文最多2000字')
      return
    }
    const operation = startMutation(setSaving)
    saveSiteMessageTemplate({ title: data.title.trim(), content: data.content }, editing?.id).then((result) => {
      if (!operation.isCurrent()) return
      if (!result.success) {
        showMutationError(result.message || '保存模板失败')
        return
      }
      addToast({ type: 'success', message: result.message || '模板保存成功' })
      setModalOpen(false)
      reload()
    }).catch((reason: unknown) => {
      if (!operation.isCurrent()) return
      showMutationError(getApiErrorMessage(reason, '保存模板失败'))
    }).finally(operation.finish)
  }

  /** 删除仅在确认后发起；后端软删除成功才关闭弹窗并刷新分页。 */
  const remove = () => {
    if (!deletingItem || !isCurrentSession() || mutation.current) return
    const operation = startMutation(setDeleting)
    deleteSiteMessageTemplate(deletingItem.id).then((result) => {
      if (!operation.isCurrent()) return
      if (!result.success) {
        showMutationError(result.message || '删除模板失败')
        return
      }
      addToast({ type: 'success', message: result.message || '模板删除成功' })
      setDeletingItem(null)
      reload()
    }).catch((reason: unknown) => {
      if (!operation.isCurrent()) return
      showMutationError(getApiErrorMessage(reason, '删除模板失败'))
    }).finally(operation.finish)
  }

  return {
    items, total, page, pageSize, loading, error, reload, setPage,
    setPageSize: (size: number) => { setPageSize(size); setPage(1) },
    modalOpen, editing, saving, openEditor, save, mutationError,
    closeEditor: () => { if (!mutation.current) setModalOpen(false) },
    deletingItem, deleting, openDelete, remove,
    closeDelete: () => { if (!mutation.current) setDeletingItem(null) },
  }
}
