/**
 * 商品定时发布规则列表页。
 *
 * 支持规则新建、按名称查询、分页、当前页勾选及单条、批量软删除。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { CalendarClock, Plus, Search, TimerReset, Trash2 } from 'lucide-react'
import { deleteScheduledPublishRules, getScheduledPublishRules, type ScheduledPublishRule } from '@/api/scheduledPublish'
import { ConfirmModal } from '@/components/common/ConfirmModal'
import { Loading } from '@/components/common/Loading'
import { Pager } from '@/components/common/Pager'
import { useAuthStore } from '@/store/authStore'
import { useUIStore } from '@/store/uiStore'
import { getApiErrorMessage } from '@/utils/apiError'
import { ScheduledPublishRuleModal } from './ScheduledPublishRuleModal'
import { ScheduledPublishRecordsModal } from './ScheduledPublishRecordsModal'

const formatInterval = (minutes: number): string => `${minutes}分钟`

const formatDateTime = (value?: string | null): string => value ? value.replace('T', ' ') : '-'

const formatTimeRange = (start: string, end: string): string =>
  start && end ? `${start} - ${end}` : '配置待补全'

const formatIntervalRange = (minimum: number, maximum: number): string =>
  minimum > 0 && maximum > 0
    ? `${formatInterval(minimum)} - ${formatInterval(maximum)}`
    : '配置待补全'

export function ScheduledPublishRules() {
  const { addToast } = useUIStore()
  const isAdmin = useAuthStore((state) => Boolean(state.user?.is_admin))
  const [rules, setRules] = useState<ScheduledPublishRule[]>([])
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [total, setTotal] = useState(0)
  const [totalPages, setTotalPages] = useState(0)
  const [keywordDraft, setKeywordDraft] = useState('')
  const [appliedKeyword, setAppliedKeyword] = useState('')
  const [loading, setLoading] = useState(true)
  const [showCreateModal, setShowCreateModal] = useState(false)
  const [editingRule, setEditingRule] = useState<ScheduledPublishRule | null>(null)
  const [recordsModal, setRecordsModal] = useState<{
    rule: ScheduledPublishRule
    type: 'publish' | 'trigger'
  } | null>(null)
  const [selectedRuleIds, setSelectedRuleIds] = useState<Set<number>>(new Set())
  const [deleteRuleIds, setDeleteRuleIds] = useState<number[] | null>(null)
  const [deleting, setDeleting] = useState(false)
  const selectAllRef = useRef<HTMLInputElement>(null)
  const deletionInProgressRef = useRef(false)
  const requestSequenceRef = useRef(0)
  const busy = loading || deleting

  const loadRules = useCallback(async (
    nextPage: number,
    nextPageSize = pageSize,
    keyword = appliedKeyword,
  ): Promise<void> => {
    const requestSequence = requestSequenceRef.current + 1
    requestSequenceRef.current = requestSequence
    setLoading(true)
    setSelectedRuleIds(new Set())
    try {
      const response = await getScheduledPublishRules(nextPage, nextPageSize, keyword)
      if (requestSequence !== requestSequenceRef.current) return
      if (!response.success || !response.data) {
        setRules([])
        setPage(nextPage)
        setTotal(0)
        setTotalPages(0)
        addToast({ type: 'error', message: response.message || '定时发布规则查询失败' })
        return
      }
      const lastPage = Math.max(1, response.data.total_pages)
      if (response.data.page > lastPage) {
        await loadRules(lastPage, nextPageSize, keyword)
        return
      }
      setRules(response.data.list)
      setPage(response.data.page)
      setPageSize(response.data.page_size)
      setTotal(response.data.total)
      setTotalPages(response.data.total_pages)
    } catch (error) {
      if (requestSequence !== requestSequenceRef.current) return
      setRules([])
      setPage(nextPage)
      setTotal(0)
      setTotalPages(0)
      addToast({ type: 'error', message: getApiErrorMessage(error, '定时发布规则查询失败') })
    } finally {
      if (requestSequence === requestSequenceRef.current) setLoading(false)
    }
  }, [addToast, appliedKeyword, pageSize])

  useEffect(() => {
    void loadRules(1, 20, '')
    return () => { requestSequenceRef.current += 1 }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const selectedCount = rules.filter((rule) => selectedRuleIds.has(rule.id)).length
  const allSelected = rules.length > 0 && selectedCount === rules.length

  useEffect(() => {
    if (selectAllRef.current) selectAllRef.current.indeterminate = selectedCount > 0 && !allSelected
  }, [allSelected, selectedCount])

  const toggleRule = (ruleId: number) => {
    setSelectedRuleIds((current) => {
      const next = new Set(current)
      if (next.has(ruleId)) next.delete(ruleId)
      else next.add(ruleId)
      return next
    })
  }

  const confirmDeleteRules = async () => {
    if (!deleteRuleIds?.length || deletionInProgressRef.current) return
    deletionInProgressRef.current = true
    setDeleting(true)
    try {
      const response = await deleteScheduledPublishRules(deleteRuleIds)
      if (!response.success || !response.data) {
        addToast({ type: 'error', message: response.message || '定时发布规则删除失败' })
        return
      }
      addToast({ type: 'success', message: response.message || `成功删除 ${response.data.success_count} 条定时发布规则` })
      setDeleteRuleIds(null)
      const lastPage = Math.max(1, Math.ceil(Math.max(0, total - response.data.success_count) / pageSize))
      await loadRules(Math.min(page, lastPage), pageSize)
    } catch (error) {
      addToast({ type: 'error', message: getApiErrorMessage(error, '定时发布规则删除失败') })
    } finally {
      deletionInProgressRef.current = false
      setDeleting(false)
    }
  }

  const handleSearch = () => {
    if (busy) return
    const keyword = keywordDraft.trim()
    setAppliedKeyword(keyword)
    void loadRules(1, pageSize, keyword)
  }

  const handleReset = () => {
    if (busy) return
    setKeywordDraft('')
    setAppliedKeyword('')
    void loadRules(1, pageSize, '')
  }

  return (
    <div className="flex min-h-0 flex-col space-y-3 sm:space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="page-title">定时发布</h1>
          <p className="page-description">{isAdmin ? '查看和管理所有用户的定时发布规则' : '配置多账号、多素材的定时发布规则，系统将按规则自动执行商品发布'}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button
            type="button" className="btn-ios-danger" disabled={busy || selectedCount === 0}
            onClick={() => setDeleteRuleIds(rules.filter((rule) => selectedRuleIds.has(rule.id)).map((rule) => rule.id))}
          >
            <Trash2 className="h-4 w-4" />批量删除{selectedCount > 0 ? `（${selectedCount}）` : ''}
          </button>
          <button type="button" className="btn-ios-primary" disabled={busy} onClick={() => setShowCreateModal(true)}>
            <Plus className="h-4 w-4" />新建定时发布规则
          </button>
        </div>
      </div>

      <div className="vben-card p-4">
        <div className="flex flex-wrap items-end gap-4">
          <div className="input-group w-full sm:w-72">
            <label className="input-label">规则名称</label>
            <div className="relative">
              <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <input
                className="input-ios pl-9"
                value={keywordDraft}
                onChange={(event) => setKeywordDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') {
                    event.preventDefault()
                    handleSearch()
                  }
                }}
                placeholder="输入规则名称关键词"
                maxLength={120}
              />
            </div>
          </div>
          <div className="ml-auto flex gap-2">
            {appliedKeyword && <button type="button" className="btn-ios-secondary" onClick={handleReset} disabled={busy}>重置</button>}
            <button type="button" className="btn-ios-primary" onClick={handleSearch} disabled={busy}>查询</button>
          </div>
        </div>
      </div>

      <div className="vben-card relative flex h-[440px] min-h-0 flex-col overflow-hidden sm:h-[520px] lg:h-[calc(100vh-270px)] lg:min-h-[440px]">
        {busy && (
          <div className="absolute inset-0 z-20 flex items-center justify-center bg-white/80 backdrop-blur-sm dark:bg-slate-900/80">
            <Loading text={deleting ? '正在删除定时发布规则...' : '正在查询定时发布规则...'} />
          </div>
        )}
        <div className="table-scroll">
          <table className="table-ios min-w-[1250px]">
            <thead>
              <tr>
                <th className="w-12 !text-center">
                  <input
                    ref={selectAllRef} type="checkbox" className="checkbox-ios" checked={allSelected}
                    disabled={busy || rules.length === 0} aria-label="全选当前页定时发布规则"
                    onChange={() => setSelectedRuleIds(allSelected ? new Set() : new Set(rules.map((rule) => rule.id)))}
                  />
                </th>
                <th>规则名称</th>
                {isAdmin && <th>所属用户</th>}
                <th>账号</th>
                <th>素材</th>
                <th>触发时间范围</th>
                <th>随机时间范围</th>
                <th>创建时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {!loading && rules.length === 0 ? (
                <tr>
                  <td colSpan={isAdmin ? 9 : 8} className="py-20 text-center">
                    <CalendarClock className="mx-auto mb-3 h-12 w-12 text-slate-300 dark:text-slate-600" />
                    <p className="text-sm text-slate-500 dark:text-slate-400">{appliedKeyword ? '没有符合查询条件的定时发布规则' : '暂无定时发布规则，请点击右上角新建'}</p>
                  </td>
                </tr>
              ) : rules.map((rule) => (
                <tr key={rule.id}>
                  <td className="!text-center">
                    <input
                      type="checkbox" className="checkbox-ios" checked={selectedRuleIds.has(rule.id)}
                      disabled={busy} aria-label={`选择定时发布规则 ${rule.rule_name}`}
                      onChange={() => toggleRule(rule.id)}
                    />
                  </td>
                  <td className="max-w-52 font-medium text-slate-900 dark:text-slate-100">{rule.rule_name}</td>
                  {isAdmin && <td className="whitespace-nowrap">{rule.owner_username || `用户#${rule.owner_id}`}</td>}
                  <td>
                    <div className="flex max-w-72 flex-wrap gap-1">
                      {rule.account_names.slice(0, 3).map((name, index) => <span key={`${rule.id}-account-${index}`} className="badge-info">{name}</span>)}
                      {rule.account_names.length > 3 && <span className="badge-gray">+{rule.account_names.length - 3}</span>}
                    </div>
                    <p className="mt-1 text-xs text-slate-400">共 {rule.account_ids.length} 个账号</p>
                  </td>
                  <td>
                    <div className="max-w-80 space-y-1">
                      {rule.material_titles.slice(0, 2).map((title, index) => <p key={`${rule.id}-material-${index}`} className="truncate text-sm">{title}</p>)}
                      {rule.material_titles.length > 2 && <p className="text-xs text-slate-400">另有 {rule.material_titles.length - 2} 条素材</p>}
                    </div>
                  </td>
                  <td><span className="badge-primary"><CalendarClock className="mr-1 h-3.5 w-3.5" />{formatTimeRange(rule.trigger_start_time, rule.trigger_end_time)}</span></td>
                  <td><span className="badge-warning"><TimerReset className="mr-1 h-3.5 w-3.5" />{formatIntervalRange(rule.interval_min_minutes, rule.interval_max_minutes)}</span></td>
                  <td className="whitespace-nowrap text-slate-500 dark:text-slate-400">{formatDateTime(rule.created_at)}</td>
                  <td>
                    <div className="flex min-w-max flex-wrap gap-x-3 gap-y-1">
                      <button type="button" className="btn-ios-link text-sm" disabled={busy} onClick={() => setEditingRule(rule)}>修改</button>
                      <button type="button" className="btn-ios-link text-sm" disabled={busy} onClick={() => setRecordsModal({ rule, type: 'publish' })}>发布记录</button>
                      <button type="button" className="btn-ios-link text-sm" disabled={busy} onClick={() => setRecordsModal({ rule, type: 'trigger' })}>触发记录</button>
                      <button
                        type="button" disabled={busy} onClick={() => setDeleteRuleIds([rule.id])}
                        className="whitespace-nowrap text-sm font-medium text-red-600 transition-colors hover:text-red-700 disabled:opacity-50 dark:text-red-400 dark:hover:text-red-300"
                      >删除</button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <Pager
          page={page}
          pageSize={pageSize}
          total={total}
          totalPages={totalPages}
          loading={busy}
          onPageChange={(nextPage) => void loadRules(nextPage)}
          onPageSizeChange={(nextPageSize) => void loadRules(1, nextPageSize)}
        />
      </div>

      {showCreateModal && (
        <ScheduledPublishRuleModal
          onClose={() => setShowCreateModal(false)}
          onSaved={() => void loadRules(1)}
        />
      )}
      {editingRule && (
        <ScheduledPublishRuleModal
          rule={editingRule}
          onClose={() => setEditingRule(null)}
          onSaved={() => void loadRules(page)}
        />
      )}
      {recordsModal && (
        <ScheduledPublishRecordsModal
          rule={recordsModal.rule}
          type={recordsModal.type}
          onClose={() => setRecordsModal(null)}
        />
      )}
      <ConfirmModal
        isOpen={deleteRuleIds !== null} type="danger" loading={deleting}
        title={deleteRuleIds?.length === 1 ? '删除定时发布规则' : '批量删除定时发布规则'}
        confirmText={deleteRuleIds?.length === 1 ? '删除' : '批量删除'}
        message={`确定要删除选中的 ${deleteRuleIds?.length ?? 0} 条定时发布规则吗？删除后不再触发新的发布，已开始的发布将完成，历史记录保留。`}
        onConfirm={() => void confirmDeleteRules()}
        onCancel={() => { if (!deletionInProgressRef.current) setDeleteRuleIds(null) }}
      />
    </div>
  )
}
