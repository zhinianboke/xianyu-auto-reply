/** 管理员发送站内信弹窗：模板与用户独立查询、多选并提交同一批次。 */
import { useEffect, useId, useRef, useState, type RefObject } from 'react'
import { Loader2, Send, X } from 'lucide-react'
import {
  dispatchSiteMessages, findAllDispatchRecipients, findDispatchRecipients, findDispatchTemplates, MAX_SITE_MESSAGE_DELIVERIES,
  type SiteMessageRecipient,
} from '@/api/siteMessageDispatch'
import type { SiteMessageTemplate } from '@/api/siteMessageTemplates'
import { SiteMessageDialog } from '@/components/common/SiteMessageDialog'
import { useAdminQueryPage } from '@/components/common/useAdminQueryPage'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage } from '@/utils/apiError'
import { forgetSendAttempt, rememberSendAttempt } from './siteMessageSendAttempt'
import { SiteMessageSelectionPanel } from './SiteMessageSelectionPanel'

const emptyKeyword = () => ''
const describeTemplate = (item: SiteMessageTemplate) => ({ name: item.title || '标题缺失', hint: item.content })
const describeRecipient = (item: SiteMessageRecipient) => ({ name: item.username, hint: item.email })

interface Props {
  senderId: number
  trigger: RefObject<HTMLButtonElement>
  fallbackFocus: RefObject<HTMLElement>
  onClose: () => void
}

/** 只发送明确勾选的交叉组合；异步期间冻结操作，未知结果重试复用请求标识。 */
export function SiteMessageSendModal({ senderId, trigger, fallbackFocus, onClose }: Props) {
  const heading = useId()
  const addToast = useUIStore((state) => state.addToast)
  const templates = useAdminQueryPage(findDispatchTemplates, emptyKeyword, '站内信模板')
  const recipients = useAdminQueryPage(findDispatchRecipients, emptyKeyword, '接收用户')
  const [selectedTemplates, setSelectedTemplates] = useState<ReadonlyMap<string, string>>(() => new Map())
  const [selectedRecipients, setSelectedRecipients] = useState<ReadonlyMap<string, string>>(() => new Map())
  const [sending, setSending] = useState(false)
  const [selectingAll, setSelectingAll] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef<AbortController | null>(null)
  const pendingSelection = useRef<AbortController | null>(null)
  const count = selectedTemplates.size * selectedRecipients.size
  const overLimit = count > MAX_SITE_MESSAGE_DELIVERIES

  useEffect(() => () => { pending.current?.abort(); pendingSelection.current?.abort() }, [])
  const close = () => { if (!pending.current) onClose() }

  /** 全部读取成功后才应用选择；关闭、换账号或失败均不覆盖原勾选。 */
  const selectAllRecipients = () => {
    if (pending.current || pendingSelection.current || recipients.loading || !recipients.isCurrentSession()) return
    const controller = new AbortController()
    pendingSelection.current = controller
    setSelectingAll(true)
    setError('')
    const isCurrent = () => !controller.signal.aborted && recipients.isCurrentSession()
    const fail = (message: string) => {
      if (!isCurrent()) return
      setError(message)
      addToast({ type: 'error', message })
    }
    void findAllDispatchRecipients(controller.signal).then(response => {
      if (!isCurrent()) return
      if (!response.success || !response.data) return fail(response.message || '选择全部用户失败')
      setSelectedRecipients(new Map(response.data.items.map(item => [item.id, item.username])))
      addToast({ type: response.data.total ? 'success' : 'info',
        message: response.data.total ? `已选择全部 ${response.data.total} 位用户` : '暂无可接收站内信的用户' })
    }, reason => fail(getApiErrorMessage(reason, '选择全部用户失败'))).finally(() => {
      if (pendingSelection.current === controller) pendingSelection.current = null
      if (isCurrent()) setSelectingAll(false)
    })
  }

  const send = () => {
    if (!count || overLimit || pending.current || pendingSelection.current || !templates.isCurrentSession()) return
    const templateIds = [...selectedTemplates.keys()].sort()
    const recipientIds = [...selectedRecipients.keys()].sort()
    const controller = new AbortController()
    pending.current = controller
    setSending(true)
    setError('')
    const isCurrent = () => !controller.signal.aborted && templates.isCurrentSession()
    const showError = (message: string) => {
      setError(message)
      addToast({ type: 'error', message })
    }

    void Promise.resolve().then(() => rememberSendAttempt(senderId, templateIds, recipientIds))
      .then((attempt) => {
        if (!isCurrent()) return
        const retryHint = '请在当前标签页按原选择重试，避免重复投递。'
        return dispatchSiteMessages({ request_id: attempt.requestId, template_ids: templateIds, recipient_ids: recipientIds }, controller.signal)
          .then((response) => {
            if (!isCurrent()) return
            if (!response.success) {
              const message = response.message || '发送站内信失败'
              return showError((response.code ?? 0) >= 50000 ? `${message}。${retryHint}` : message)
            }
            const finish = (warning?: string) => {
              if (!isCurrent()) return
              addToast({ type: 'success', message: response.message || `已发送${count}条站内信` })
              if (warning) addToast({ type: 'warning', message: warning })
              onClose()
            }
            return Promise.resolve().then(() => forgetSendAttempt(attempt))
              .then(() => finish(), () => finish('发送已确认，但浏览器未能清除本次重试记录'))
          }, (reason: unknown) => {
            if (isCurrent()) showError(`${getApiErrorMessage(reason, '发送结果待确认')}。${retryHint}`)
          })
      }, () => {
        if (isCurrent()) showError('浏览器无法保存发送请求标识，本次未发送，请检查浏览器会话存储后重试。')
      }).finally(() => {
        if (pending.current === controller) pending.current = null
        if (isCurrent()) setSending(false)
      })
  }

  return (
      <SiteMessageDialog labelledBy={heading} className="max-w-6xl" returnFocusRef={trigger} fallbackFocusRef={fallbackFocus}>
        <div className="modal-header">
          <h2 id={heading} className="modal-title">发送站内信</h2>
          <button type="button" aria-label="关闭发送弹窗" onClick={close} disabled={sending} className="modal-close disabled:opacity-50"><X className="h-5 w-5" /></button>
        </div>
        <div className="modal-body min-w-0 p-3 sm:p-5">
          <p className="mb-4 text-sm text-slate-500 dark:text-slate-400">每位选中的用户都会收到所有选中的模板，翻页和查询不会清空勾选。</p>
          <div className="grid min-w-0 items-start gap-4 md:grid-cols-2">
            <SiteMessageSelectionPanel title="站内信模板" placeholder="搜索标题或正文" query={templates} selected={selectedTemplates}
              setSelected={setSelectedTemplates} describe={describeTemplate} disabled={sending} />
            <SiteMessageSelectionPanel title="接收用户" placeholder="搜索用户名或邮箱" query={recipients} selected={selectedRecipients}
              setSelected={setSelectedRecipients} describe={describeRecipient} disabled={sending || selectingAll}
              selectAll={{ loading: selectingAll, onSelect: selectAllRecipients }} />
          </div>
        </div>
        <div className="modal-footer flex-wrap px-3 sm:px-6" aria-busy={sending}>
          <div className="mr-auto min-w-0 text-sm text-slate-600 dark:text-slate-300" aria-live="polite">
            <p>{selectedTemplates.size} 个模板 × {selectedRecipients.size} 位用户，预计发送 {count} 条</p>
            {overLimit && <p className="mt-1 text-red-600 dark:text-red-400">一次最多发送 {MAX_SITE_MESSAGE_DELIVERIES} 条，请减少选择或分批发送。</p>}
            {error && <p role="alert" className="mt-1 break-words text-red-600 dark:text-red-400">{error}</p>}
          </div>
          <button type="button" className="btn-ios-secondary" onClick={close} disabled={sending}>关闭</button>
          <button type="button" className="btn-ios-primary" onClick={send} disabled={!count || overLimit || sending || selectingAll}>
            {sending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}{sending ? '发送中…' : '发送'}
          </button>
        </div>
      </SiteMessageDialog>
  )
}
