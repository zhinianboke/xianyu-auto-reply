import { useEffect, useMemo, useRef, useState } from 'react'
import { Calendar, MessageSquare, RefreshCw } from 'lucide-react'
import { getAccountDetails } from '@/api/accounts'
import { getAutoReplyLogs, type AutoReplyLogItem } from '@/api/autoReplyLogs'
import { Select } from '@/components/common/Select'
import { Pager } from '@/components/common/Pager'
import { PageLoading } from '@/components/common/Loading'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage } from '@/utils/request'
import { formatBeijingDateTime, getBeijingDateInputValue } from '@/utils/date'
import type { AccountDetail } from '@/types'

const REPLY_STRATEGY_LABELS: Record<string, string> = {
  keyword: '关键词回复',
  ai: 'AI回复',
  default: '默认回复',
  auto_delivery: '自动发货',
}

const DEFAULT_SCOPE_LABELS: Record<string, string> = {
  item: '商品默认',
  account: '账号默认',
}

const REPLY_MODE_LABELS: Record<string, string> = {
  text: '文本',
  image: '图片',
  text_image: '图文',
}

const MATCHED_RULE_TYPE_LABELS: Record<string, string> = {
  keyword_item: '商品关键词',
  keyword_common: '通用关键词',
  ai: 'AI回复',
  default_item: '商品默认回复',
  default_account: '账号默认回复',
}

const DECISION_REASON_LABELS: Record<string, string> = {
  processing: '处理中',
  self_message: '本人发送消息',
  system_message: '系统消息',
  auto_delivery_trigger: '自动发货触发消息',
  item_not_belong: '商品不属于当前账号',
  duplicate_message: '重复消息',
  skip_reply_filter: '命中过滤规则',
  reply_sent: '已发送回复',
  send_failed: '发送失败',
  no_rule_matched: '未匹配回复规则',
  failed: '处理失败',
  auto_delivery: '自动发货',
  chat_paused: '会话已暂停',
  chat_paused_after_delay: '延迟后会话已暂停',
  reply_cancelled: '回复已取消',
  empty_reply: '回复内容为空',
  default_reply_once: '默认回复仅回复一次',
  manual_reply_ai_paused: '人工回复后暂停 AI',
}

function buildStrategyLabel(log: AutoReplyLogItem) {
  if (log.reply_strategy === 'default' && log.default_reply_scope) {
    return DEFAULT_SCOPE_LABELS[log.default_reply_scope] || `默认回复(${log.default_reply_scope})`
  }
  return REPLY_STRATEGY_LABELS[log.reply_strategy] || log.reply_strategy || '-'
}

function buildReplyModeLabel(value?: string | null) {
  if (!value) {
    return '-'
  }
  return REPLY_MODE_LABELS[value] || value
}

function buildMatchedRuleTypeLabel(value?: string | null) {
  if (!value) {
    return '-'
  }
  return MATCHED_RULE_TYPE_LABELS[value] || value
}

function buildDecisionReasonLabel(value?: string | null) {
  if (!value) {
    return '-'
  }
  return DECISION_REASON_LABELS[value] || value
}

const SEND_STATUS_LABELS: Record<string, string> = {
  success: '发送成功',
  failed: '发送失败',
  unknown: '待确认',
  timeout: '超时',
  paused: '暂停回复',
}

const SEND_STATUS_CLASSES: Record<string, string> = {
  success: 'text-green-600 dark:text-green-400',
  failed: 'text-red-600 dark:text-red-400',
  unknown: 'text-slate-500 dark:text-slate-400',
  timeout: 'text-amber-600 dark:text-amber-400',
  paused: 'text-yellow-600 dark:text-yellow-400',
}

function buildSendStatusLabel(value?: string | null, isPreReply = false) {
  const key = value || 'unknown'
  const label = isPreReply && key === 'unknown' ? '结果未知' : (SEND_STATUS_LABELS[key] || key)
  const cls = SEND_STATUS_CLASSES[key] || SEND_STATUS_CLASSES.unknown
  return <span className={`font-medium ${cls}`}>{label}</span>
}

function renderText(value?: string | null) {
  if (!value) {
    return '-'
  }
  return value
}

export function AutoReplyLogs() {
  const { addToast } = useUIStore()
  const today = getBeijingDateInputValue()
  const [loading, setLoading] = useState(true)
  const [accountsLoading, setAccountsLoading] = useState(true)
  const [logs, setLogs] = useState<AutoReplyLogItem[]>([])
  const [accounts, setAccounts] = useState<AccountDetail[]>([])
  const [selectedAccount, setSelectedAccount] = useState('')
  const [selectedItemId, setSelectedItemId] = useState('')
  const [selectedRuleType, setSelectedRuleType] = useState('')
  const [selectedSendStatus, setSelectedSendStatus] = useState('')
  const [messageType, setMessageType] = useState('auto_reply')
  const [startDate, setStartDate] = useState(today)
  const [endDate, setEndDate] = useState(today)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [total, setTotal] = useState(0)
  const [totalPages, setTotalPages] = useState(0)
  const logsRequestId = useRef(0)
  const [showingPreReplies, setShowingPreReplies] = useState(false)
  const appliedFilters = useRef<Parameters<typeof getAutoReplyLogs>[0]>({
    start_date: today,
    end_date: today,
  })

  const accountOptions = useMemo(
    () => [
      { value: '', label: '全部账号', key: 'all' },
      ...accounts.map((account) => ({
        value: account.id,
        label: account.note ? `${account.id} (${account.note})` : account.id,
        key: account.pk?.toString() || account.id,
      })),
    ],
    [accounts]
  )

  const loadAccounts = async () => {
    try {
      setAccountsLoading(true)
      const data = await getAccountDetails()
      setAccounts(data)
    } catch (error) {
      addToast({ type: 'error', message: getApiErrorMessage(error, '加载账号列表失败') })
    } finally {
      setAccountsLoading(false)
    }
  }

  const loadLogs = async (nextPage: number = page, nextPageSize: number = pageSize) => {
    const requestId = ++logsRequestId.current
    const filters = appliedFilters.current
    try {
      setLoading(true)
      const result = await getAutoReplyLogs({
        ...filters,
        page: nextPage,
        page_size: nextPageSize,
      })
      if (requestId !== logsRequestId.current) return
      if (result.success) {
        setLogs(result.data || [])
        setShowingPreReplies(filters?.ai_pre_reply_only === true)
        setPage(result.page)
        setPageSize(result.page_size)
        setTotal(result.total)
        setTotalPages(result.total_pages)
        return
      }
      setLogs([])
      setTotal(0)
      setTotalPages(0)
      addToast({ type: 'error', message: result.message || '加载消息日志失败' })
    } catch (error) {
      if (requestId !== logsRequestId.current) return
      setLogs([])
      setTotal(0)
      setTotalPages(0)
      addToast({ type: 'error', message: getApiErrorMessage(error, '加载消息日志失败') })
    } finally {
      if (requestId === logsRequestId.current) setLoading(false)
    }
  }

  useEffect(() => {
    loadAccounts()
  }, [])

  useEffect(() => {
    void loadLogs(1, pageSize)
    return () => { logsRequestId.current += 1 }
  }, [])

  const handleSearch = () => {
    if (loading) return
    appliedFilters.current = {
      account_id: selectedAccount || undefined,
      item_id: selectedItemId.trim() || undefined,
      start_date: startDate || undefined,
      end_date: endDate || undefined,
      matched_rule_type: messageType === 'auto_reply' ? (selectedRuleType || undefined) : undefined,
      send_status: selectedSendStatus || undefined,
      message_type: messageType === 'auto_delivery' ? 'auto_delivery' : 'auto_reply',
      ai_pre_reply_only: messageType === 'ai_pre_reply',
    }
    loadLogs(1, pageSize)
  }

  const handleReset = () => {
    if (loading) return
    setSelectedAccount('')
    setSelectedItemId('')
    setStartDate(today)
    setEndDate(today)
    setSelectedRuleType('')
    setSelectedSendStatus('')
    setMessageType('auto_reply')
    appliedFilters.current = { start_date: today, end_date: today }
    void loadLogs(1, pageSize)
  }

  const filters = appliedFilters.current
  const hasAppliedFilters = Boolean(filters && (
    filters.account_id || filters.item_id || filters.matched_rule_type || filters.send_status
    || filters.message_type === 'auto_delivery' || filters.ai_pre_reply_only
    || filters.start_date !== today || filters.end_date !== today
  ))

  const handlePageChange = (nextPage: number) => {
    if (nextPage < 1 || nextPage > totalPages) {
      return
    }
    loadLogs(nextPage, pageSize)
  }

  const handlePageSizeChange = (nextPageSize: number) => {
    loadLogs(1, nextPageSize)
  }

  if ((loading && logs.length === 0) || accountsLoading) {
    return <PageLoading />
  }

  return (
    <div className="space-y-4">
      <div className="page-header flex-between">
        <div>
          <h1 className="page-title">消息日志</h1>
          <p className="page-description">查看自动回复成功明细、自动发货和 AI 前置确认记录</p>
        </div>
        <button onClick={() => loadLogs()} className="btn-ios-secondary" disabled={loading}>
          <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
          刷新
        </button>
      </div>

      <div className="vben-card">
        <div className="vben-card-body">
          <form className="flex flex-wrap items-end gap-4" onSubmit={(event) => {
            event.preventDefault()
            handleSearch()
          }}>
            <div className="input-group min-w-[220px]">
              <label className="input-label">筛选账号</label>
              <Select
                value={selectedAccount}
                onChange={setSelectedAccount}
                options={accountOptions}
                placeholder="全部账号"
              />
            </div>
            <div className="input-group min-w-[220px]">
              <label className="input-label">商品 ID</label>
              <input
                type="text"
                value={selectedItemId}
                onChange={(e) => setSelectedItemId(e.target.value)}
                placeholder="请输入商品 ID"
                className="input-ios"
              />
            </div>
            <div className="input-group">
              <label className="input-label">开始日期</label>
              <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} className="input-ios" />
            </div>
            <div className="input-group">
              <label className="input-label">结束日期</label>
              <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} className="input-ios" />
            </div>
            <div className="input-group min-w-[160px]">
              <label className="input-label">消息类型</label>
              <select
                value={messageType}
                onChange={(e) => {
                  setMessageType(e.target.value)
                  setSelectedSendStatus('')
                }}
                className="input-ios"
              >
                <option value="auto_reply">自动回复</option>
                <option value="auto_delivery">自动发货</option>
                <option value="ai_pre_reply">AI 前置确认</option>
              </select>
            </div>
            {messageType === 'auto_reply' && (
              <div className="input-group min-w-[160px]">
                <label className="input-label">规则类型</label>
                <select
                  value={selectedRuleType}
                  onChange={(e) => setSelectedRuleType(e.target.value)}
                  className="input-ios"
                >
                  <option value="">全部类型</option>
                  <option value="keyword_item">商品关键词</option>
                  <option value="keyword_common">通用关键词</option>
                  <option value="ai">AI回复</option>
                  <option value="default_item">商品默认回复</option>
                  <option value="default_account">账号默认回复</option>
                </select>
              </div>
            )}
            <div className="input-group min-w-[160px]">
              <label className="input-label">发送状态</label>
              <select
                value={selectedSendStatus}
                onChange={(e) => setSelectedSendStatus(e.target.value)}
                className="input-ios"
              >
                <option value="">全部状态</option>
                <option value="success">发送成功</option>
                <option value="failed">发送失败</option>
                <option value="unknown">{messageType === 'ai_pre_reply' ? '结果未知' : '待确认'}</option>
                <option value="timeout">超时</option>
                {messageType !== 'ai_pre_reply' && <option value="paused">暂停回复</option>}
              </select>
            </div>
            <div className="ml-auto flex items-center gap-2">
              {hasAppliedFilters && (
                <button type="button" onClick={handleReset} className="btn-ios-secondary" disabled={loading}>
                  重置
                </button>
              )}
              <button type="submit" className="btn-ios-primary" disabled={loading}>
                <Calendar className="w-4 h-4" />
                查询
              </button>
            </div>
          </form>
        </div>
      </div>

      <div className="vben-card flex flex-col" style={{ height: 'calc(100vh - 340px)', minHeight: '420px' }}>
        <div className="vben-card-header flex-shrink-0 flex-between">
          <h2 className="vben-card-title">
            <MessageSquare className="w-4 h-4 text-blue-500" />
            回复明细
          </h2>
          <span className="badge-primary">{total} 条记录</span>
        </div>
        <div className="table-scroll">
          {loading ? (
            <div className="flex justify-center py-8">
              <RefreshCw className="w-6 h-6 animate-spin text-blue-500" />
            </div>
          ) : (
            <table className="table-ios min-w-[1900px]">
              <thead className="sticky top-0 bg-white dark:bg-slate-800 z-[1]">
                <tr>
                  <th>所属用户</th>
                  <th>账号</th>
                  <th>发送方</th>
                  <th>商品</th>
                  <th>商品 ID</th>
                  <th>订单号</th>
                  <th>策略</th>
                  <th>回复类型</th>
                  <th>命中关键词</th>
                  <th>规则类型</th>
                  <th>收到消息时间</th>
                  <th>收到消息</th>
                  <th>回复内容</th>
                  <th>发送状态</th>
                  <th>发送失败原因</th>
                  <th>AI模型</th>
                  <th>会话ID</th>
                  <th>消息ID</th>
                  <th>决策原因</th>
                  <th>创建时间</th>
                </tr>
              </thead>
              <tbody>
                {logs.length === 0 ? (
                  <tr>
                    <td colSpan={20}>
                      <div className="empty-state py-8">
                        <p className="text-slate-500 dark:text-slate-400">暂无消息日志</p>
                      </div>
                    </td>
                  </tr>
                ) : (
                  logs.map((log) => (
                    <tr key={log.id}>
                      <td className="align-top min-w-[140px]">
                        <div>{renderText(log.owner_username)}</div>
                        <div className="text-xs text-slate-500 dark:text-slate-400">{renderText(log.owner_id?.toString())}</div>
                      </td>
                      <td className="align-top min-w-[180px]">
                        <div className="font-medium text-blue-600 dark:text-blue-400">{renderText(log.account_id)}</div>
                        <div className="text-xs text-slate-500 dark:text-slate-400">{renderText(log.account_name)}</div>
                      </td>
                      <td className="align-top min-w-[180px]">
                        <div>{renderText(log.sender_user_name)}</div>
                        <div className="text-xs text-slate-500 dark:text-slate-400">{renderText(log.sender_user_id)}</div>
                      </td>
                      <td className="align-top min-w-[220px]">
                        <div className="font-medium">{renderText(log.item_title)}</div>
                      </td>
                      <td className="align-top min-w-[180px] break-all">{renderText(log.item_id)}</td>
                      <td className="align-top min-w-[180px] break-all">{renderText(log.order_no)}</td>
                      <td className="align-top whitespace-nowrap">{buildStrategyLabel(log)}</td>
                      <td className="align-top whitespace-nowrap">{buildReplyModeLabel(log.reply_mode)}</td>
                      <td className="align-top min-w-[160px] break-all">{renderText(log.matched_keyword)}</td>
                      <td className="align-top whitespace-nowrap">{buildMatchedRuleTypeLabel(log.matched_rule_type)}</td>
                      <td className="align-top whitespace-nowrap">{formatBeijingDateTime(log.source_message_time)}</td>
                      <td className="align-top min-w-[260px] max-w-[320px] whitespace-pre-wrap break-words">{renderText(log.source_message)}</td>
                      <td className="align-top min-w-[300px] max-w-[360px] whitespace-pre-wrap break-words">
                        {log.ai_pre_reply_status && (
                          <div className="mb-2 text-xs text-slate-600 dark:text-slate-400">
                            前置确认 {!showingPreReplies && buildSendStatusLabel(log.ai_pre_reply_status, true)}
                            {log.ai_pre_reply_text && <div>{log.ai_pre_reply_text}</div>}
                            {!showingPreReplies && log.ai_pre_reply_message && <div>{log.ai_pre_reply_message}</div>}
                          </div>
                        )}
                        <div>{renderText(log.reply_text)}</div>
                        {log.reply_image_url ? (
                          <div className="mt-1 text-xs text-blue-600 dark:text-blue-400 break-all">{log.reply_image_url}</div>
                        ) : null}
                      </td>
                      <td className="align-top whitespace-nowrap">
                        {buildSendStatusLabel(showingPreReplies ? log.ai_pre_reply_status : log.send_status, showingPreReplies)}
                      </td>
                      <td className="align-top min-w-[220px] max-w-[320px] whitespace-pre-wrap break-words text-red-600 dark:text-red-400">
                        {renderText(showingPreReplies ? log.ai_pre_reply_message : log.send_fail_reason)}
                      </td>
                      <td className="align-top min-w-[180px]">
                        <div>{renderText(log.ai_model_name)}</div>
                        <div className="text-xs text-slate-500 dark:text-slate-400">{renderText(log.ai_provider_name)}</div>
                      </td>
                      <td className="align-top min-w-[180px] break-all">{renderText(log.chat_id)}</td>
                      <td className="align-top min-w-[180px] break-all">{renderText(log.source_message_id)}</td>
                      <td className="align-top min-w-[180px] break-all">{buildDecisionReasonLabel(log.decision_reason)}</td>
                      <td className="align-top whitespace-nowrap">{formatBeijingDateTime(log.created_at)}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          )}
        </div>

        <Pager
          page={page}
          pageSize={pageSize}
          total={total}
          totalPages={totalPages}
          loading={loading}
          onPageChange={handlePageChange}
          onPageSizeChange={handlePageSizeChange}
        />
      </div>
    </div>
  )
}
