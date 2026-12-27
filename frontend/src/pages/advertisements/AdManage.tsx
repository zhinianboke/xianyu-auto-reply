/**
 * 广告管理页面（管理员）
 * 
 * 功能：
 * 1. 分页查询广告，支持申请用户、状态、类型和未到期筛选
 * 2. 复核/取消复核广告
 * 3. 修改、删除广告
 * 4. 支持图片预览
 */
import { backendMediaUrl } from '@/utils/backendAddress'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { motion } from 'framer-motion'
import {
  Megaphone,
  RefreshCw,
  X,
  CheckCircle,
  Clock,
  DollarSign,
} from 'lucide-react'
import {
  getAllAds,
  approveAd,
  rejectAd,
  deleteAdAdmin,
  updateAdAdmin,
} from '@/api/advertisements'
import type { Advertisement, AdvertisementAdminUpdate } from '@/api/advertisements'
import { useUIStore } from '@/store/uiStore'
import { selectAdminUserId, useAuthStore } from '@/store/authStore'
import { Loading } from '@/components/common/Loading'
import { Pager } from '@/components/common/Pager'
import { useViewportContentHeight } from '@/components/common/useViewportContentHeight'
import { ConfirmModal } from '@/components/common/ConfirmModal'
import { AdvertisementFormModal } from './AdvertisementFormModal'
import { AdManageFilters, type AdManageFilterValues } from './AdManageFilters'
import { useAdvertisementStatuses, useAdvertisementTypes } from './useAdvertisementTypes'
import { getApiErrorMessage } from '@/utils/apiError'

const initialFilters: AdManageFilterValues = { status: '', type: '', userKeyword: '', unexpiredOnly: false }

export default function AdManage() {
  const { containerRef, height } = useViewportContentHeight<HTMLDivElement>()
  const compact = height > 0 && height < 420
  // 先给表头和至少一行留空间，再把剩余高度分给可独立滚动的筛选区和分页区。
  const reservedHeight = compact ? 104 + 8 + 2 : 120 + 64 + 16 + 2
  const controlsHeight = Math.max(0, height - reservedHeight)
  const pagerHeight = Math.min(compact ? 48 : 176, Math.floor(controlsHeight / 2))
  const tableScrollRef = useRef<HTMLDivElement>(null)
  const { addToast } = useUIStore()
  const { adTypeOptions, typesLoading, typesError, reloadTypes } = useAdvertisementTypes()
  const { token, isAuthenticated, _hasHydrated } = useAuthStore()
  const adminUserId = useAuthStore(selectAdminUserId)
  const { adStatusOptions, statusesLoading, statusesError, reloadStatuses } = useAdvertisementStatuses(adminUserId !== null)
  const statusLabels = new Map(adStatusOptions.map(({ value, label }) => [value, label]))

  const [loading, setLoading] = useState(true)
  const [listError, setListError] = useState('')
  const [ads, setAds] = useState<Advertisement[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [filterDraft, setFilterDraft] = useState(initialFilters)
  const [activeFilters, setActiveFilters] = useState(initialFilters)
  const hasActiveFilters = Object.values(activeFilters).some(Boolean)
  const [listRevision, setListRevision] = useState(0)

  // 编辑弹窗
  const [editAd, setEditAd] = useState<Advertisement | null>(null)
  const [formTitle, setFormTitle] = useState('')
  const [formContent, setFormContent] = useState('')
  const [formLink, setFormLink] = useState('')
  const [formExpireDate, setFormExpireDate] = useState('')
  const [formImageUrl, setFormImageUrl] = useState('')
  const [formAdType, setFormAdType] = useState('text')
  const [formStatus, setFormStatus] = useState('')
  const [saving, setSaving] = useState(false)
  const statusChanged = editAd !== null && formStatus !== editAd.status
  const statusInputDisabled = statusesLoading || Boolean(statusesError) || !adStatusOptions.length
  const statusSaveBlocked = statusChanged && (statusInputDisabled || !statusLabels.has(formStatus))

  // 图片预览
  const [previewImage, setPreviewImage] = useState<string | null>(null)

  // 删除确认
  const [deleteConfirm, setDeleteConfirm] = useState<{ open: boolean; ad: Advertisement | null }>({
    open: false,
    ad: null,
  })
  const [deleting, setDeleting] = useState(false)

  // 写操作完成后只触发刷新，由 effect 使用最新的筛选和页码。
  const refreshAds = () => setListRevision((revision) => revision + 1)

  // 切换查询或页码时从首行开始；同页刷新保留滚动位置。
  useLayoutEffect(() => {
    if (tableScrollRef.current) tableScrollRef.current.scrollTop = 0
  }, [activeFilters, page, pageSize])

  useEffect(() => {
    if (!_hasHydrated || !isAuthenticated || !token || adminUserId === null) return
    let current = true
    const showListError = (message: string) => {
      setAds([])
      setTotal(0)
      setListError(message)
      addToast({ type: 'error', message })
    }
    const loadAds = async () => {
      setLoading(true)
      setListError('')
      try {
        const result = await getAllAds({
          page,
          page_size: pageSize,
          status: activeFilters.status || undefined,
          ad_type: activeFilters.type || undefined,
          user_keyword: activeFilters.userKeyword || undefined,
          unexpired_only: activeFilters.unexpiredOnly,
        })
        if (!current) return
        if (result.success && result.data) {
          const lastPage = Math.max(1, Math.ceil(result.data.total / pageSize))
          if (page > lastPage) {
            setAds([])
            setTotal(result.data.total)
            setPage(lastPage)
            return
          }
          setAds(result.data.items)
          setTotal(result.data.total)
        } else showListError(result.message || '加载广告列表失败')
      } catch (error: unknown) {
        if (current) showListError(getApiErrorMessage(error, '加载广告列表失败'))
      }
      if (current) setLoading(false)
    }
    void loadAds()
    return () => { current = false }
  }, [_hasHydrated, isAuthenticated, token, adminUserId, page, pageSize, activeFilters, listRevision, addToast])

  // 点击「查询」：使用当前筛选草稿回到第 1 页并加载
  const handleSearch = () => {
    setPage(1)
    setActiveFilters({ ...filterDraft, userKeyword: filterDraft.userKeyword.trim() })
  }

  // 点击「重置」：清空筛选并重新加载
  const handleReset = () => {
    setFilterDraft(initialFilters)
    setPage(1)
    setActiveFilters(initialFilters)
  }

  const openEditModal = (ad: Advertisement) => {
    setEditAd(ad)
    setFormTitle(ad.title)
    setFormContent(ad.content || '')
    setFormLink(ad.link || '')
    setFormExpireDate(ad.expire_date || '')
    setFormImageUrl(ad.image_url || '')
    setFormAdType(ad.ad_type)
    setFormStatus(ad.status)
  }

  const handleSave = async () => {
    if (!editAd || adminUserId === null || saving || statusSaveBlocked) return
    const changes: AdvertisementAdminUpdate = {}
    if (formTitle.trim() !== editAd.title.trim()) changes.title = formTitle.trim()
    if (formAdType !== editAd.ad_type) changes.ad_type = formAdType
    if (formContent !== (editAd.content ?? '')) changes.content = formContent || null
    if (formLink !== (editAd.link ?? '')) changes.link = formLink || null
    if (formExpireDate !== (editAd.expire_date ?? '')) changes.expire_date = formExpireDate || null
    if (formImageUrl !== (editAd.image_url ?? '')) changes.image_url = formImageUrl || null
    if (statusChanged) changes.status = formStatus
    if (changes.title === '') {
      addToast({ type: 'warning', message: '请输入标题' })
      return
    }
    if (changes.ad_type && (typesLoading || typesError || !adTypeOptions.some((option) => option.value === changes.ad_type))) {
      addToast({ type: 'warning', message: typesError || '请等待广告类型加载完成' })
      return
    }
    if (!Object.keys(changes).length) {
      addToast({ type: 'info', message: '没有需要保存的修改' })
      setEditAd(null)
      return
    }
    setSaving(true)
    try {
      const result = await updateAdAdmin(editAd.id, changes)
      if (result.success) {
        addToast({ type: 'success', message: '保存成功' })
        setEditAd(null)
        refreshAds()
      } else {
        addToast({ type: 'error', message: result.message || '保存失败' })
      }
    } catch (error: unknown) {
      addToast({ type: 'error', message: getApiErrorMessage(error, '保存失败') })
    } finally {
      setSaving(false)
    }
  }

  const handleApprove = async (ad: Advertisement) => {
    try {
      const result = await approveAd(ad.id)
      if (result.success) {
        addToast({ type: 'success', message: '复核成功' })
        refreshAds()
      } else {
        addToast({ type: 'error', message: result.message || '操作失败' })
      }
    } catch (error: unknown) {
      addToast({ type: 'error', message: getApiErrorMessage(error, '操作失败') })
    }
  }

  const handleReject = async (ad: Advertisement) => {
    try {
      const result = await rejectAd(ad.id)
      if (result.success) {
        addToast({ type: 'success', message: '已取消复核' })
        refreshAds()
      } else {
        addToast({ type: 'error', message: result.message || '操作失败' })
      }
    } catch (error: unknown) {
      addToast({ type: 'error', message: getApiErrorMessage(error, '操作失败') })
    }
  }

  const handleDelete = async (ad: Advertisement) => {
    setDeleting(true)
    try {
      const result = await deleteAdAdmin(ad.id)
      if (result.success) {
        addToast({ type: 'success', message: '删除成功' })
        setDeleteConfirm({ open: false, ad: null })
        refreshAds()
      } else {
        addToast({ type: 'error', message: result.message || '删除失败' })
      }
    } catch (error: unknown) {
      addToast({ type: 'error', message: getApiErrorMessage(error, '删除失败') })
    } finally {
      setDeleting(false)
    }
  }

  return (
    <div ref={containerRef} className={`flex min-h-0 min-w-0 flex-col overflow-hidden ${compact ? 'gap-2' : 'gap-4'}`}
      style={height ? { height } : undefined}>
      <div role="region" aria-label="广告查询条件"
        className="shrink-0 space-y-3 overflow-y-auto"
        style={height ? { maxHeight: controlsHeight - pagerHeight } : undefined}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h1 className="page-title">广告管理</h1>
            <p className="page-description">管理所有广告申请</p>
          </div>
          <button type="button" onClick={refreshAds} className="btn-ios-secondary">
            <RefreshCw className="w-4 h-4" />
            刷新
          </button>
        </div>

        <AdManageFilters filters={filterDraft} onChange={setFilterDraft}
          statusOptions={adStatusOptions} typeOptions={adTypeOptions}
          statusDisabled={statusInputDisabled} typeDisabled={typesLoading || Boolean(typesError)}
          hasActiveFilters={hasActiveFilters} onSearch={handleSearch} onReset={handleReset} />

        {typesError && !editAd && <div role="alert" className="flex flex-wrap items-center gap-2 break-all text-sm text-red-600 dark:text-red-400">
          <span>{typesError}</span><button type="button" onClick={() => void reloadTypes()} className="btn-ios-secondary">重新加载类型</button>
        </div>}
        {statusesError && !editAd && <div role="alert" className="flex flex-wrap items-center gap-2 break-all text-sm text-red-600 dark:text-red-400">
          <span>{statusesError}</span><button type="button" onClick={() => void reloadStatuses()} className="btn-ios-secondary">重新加载状态</button>
        </div>}
      </div>
      {/* 表格 */}
      <motion.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }}
        className="vben-card flex min-h-0 flex-1 flex-col overflow-hidden">
        <div className={`vben-card-header shrink-0${compact ? ' sr-only' : ''}`}>
          <h2 className="vben-card-title">
            <Megaphone className="w-4 h-4" />
            广告列表
          </h2>
          {!listError && <span className="badge-primary">{total} 条</span>}
        </div>
        <div className="relative flex min-h-0 flex-1 flex-col" aria-busy={loading}>
          {loading && <div role="status" className="absolute inset-0 z-20 flex items-center justify-center bg-white/80 dark:bg-slate-900/80 backdrop-blur-sm"><Loading text="加载中…" /></div>}
          {ads.length > 0 ? <div ref={tableScrollRef} className="table-scroll">
            <table className={`table-ios !min-w-[900px] whitespace-nowrap text-sm${compact ? ' [&_td]:py-2 [&_th]:py-2' : ''}`}>
              <thead className="bg-slate-50 dark:bg-slate-800 sticky top-0">
                <tr>
                  <th className="px-4 py-3 text-left font-medium">标题</th>
                  <th className="px-4 py-3 text-left font-medium">申请用户</th>
                  <th className="px-4 py-3 text-left font-medium">类型</th>
                  <th className="px-4 py-3 text-left font-medium">图片</th>
                  <th className="px-4 py-3 text-left font-medium" aria-sort="descending">到期日</th>
                  <th className="px-4 py-3 text-left font-medium">状态</th>
                  <th className="px-4 py-3 text-left font-medium">创建时间</th>
                  <th className="px-4 py-3 text-center font-medium">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-slate-700">
                {ads.map((ad) => (
                    <tr key={ad.id} className="hover:bg-slate-50 dark:hover:bg-slate-800/50">
                      <td className="px-4 py-3">
                        <div className="max-w-[200px] truncate" title={ad.title}>
                          {ad.title}
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <div className="max-w-[200px] truncate" title={ad.username || ''}>{ad.username || '-'}</div>
                        {ad.email && <div className="max-w-[200px] truncate text-xs text-slate-500 dark:text-slate-400"
                          title={ad.email}>{ad.email}</div>}
                      </td>
                      <td className="px-4 py-3">
                        {ad.ad_type_label || adTypeOptions.find((option) => option.value === ad.ad_type)?.label || ad.ad_type}
                      </td>
                      <td className="px-4 py-3">
                        {ad.image_url ? (
                          <img
                            src={backendMediaUrl(ad.image_url)}
                            alt=""
                            className="w-12 h-12 object-cover rounded cursor-pointer hover:opacity-80"
                            onClick={() => setPreviewImage(ad.image_url!)}
                          />
                        ) : (
                          <span className="text-slate-400">-</span>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        {ad.expire_date || <span className="text-slate-400">-</span>}
                      </td>
                      <td className="px-4 py-3">
                        {ad.status === 'approved' ? (
                          <span className="badge-success flex items-center gap-1 w-fit">
                            <CheckCircle className="w-3 h-3" />
                            {statusLabels.get(ad.status) ?? '状态名称未加载'}
                          </span>
                        ) : ad.status === 'unpaid' ? (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400 w-fit">
                            <DollarSign className="w-3 h-3" />
                            {statusLabels.get(ad.status) ?? '状态名称未加载'}
                          </span>
                        ) : ad.status === 'pending' ? (
                          <span className="badge-warning flex items-center gap-1 w-fit">
                            <Clock className="w-3 h-3" />
                            {statusLabels.get(ad.status) ?? '状态名称未加载'}
                          </span>
                        ) : (
                          <span className="text-slate-600 dark:text-slate-300">{statusLabels.get(ad.status) ?? '状态名称未加载'}</span>
                        )}
                      </td>
                      <td className="px-4 py-3 text-slate-500">
                        {ad.created_at ? new Date(ad.created_at).toLocaleString('zh-CN') : '-'}
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex items-center justify-center gap-1">
                          {ad.status === 'pending' ? (
                            <button
                              onClick={() => handleApprove(ad)}
                              className="p-1.5 text-green-600 hover:bg-green-50 dark:hover:bg-green-900/20 rounded"
                              title="复核"
                            >
                              复核
                            </button>
                          ) : ad.status === 'approved' ? (
                            <button
                              onClick={() => handleReject(ad)}
                              className="p-1.5 text-amber-600 hover:bg-amber-50 dark:hover:bg-amber-900/20 rounded"
                              title="取消复核"
                            >
                              取消复核
                            </button>
                          ) : null}
                          <button
                            onClick={() => openEditModal(ad)}
                            className="p-1.5 text-blue-600 hover:bg-blue-50 dark:hover:bg-blue-900/20 rounded"
                            title="编辑"
                          >
                            编辑
                          </button>
                          <button
                            onClick={() => setDeleteConfirm({ open: true, ad })}
                            className="p-1.5 text-red-600 hover:bg-red-50 dark:hover:bg-red-900/20 rounded"
                            title="删除"
                          >
                            删除
                          </button>
                        </div>
                      </td>
                    </tr>
                ))}
              </tbody>
            </table>
          </div> : !loading && (
            <div className="min-h-0 flex-1 overflow-y-auto px-4 py-2 text-center text-sm">
              {listError ? <div role="alert" className="flex min-h-full flex-col items-center justify-center gap-2 break-all text-red-600 dark:text-red-400">
                <span>{listError}</span>
                <button type="button" onClick={refreshAds} className="btn-ios-secondary">重新加载列表</button>
              </div> : <div role="status" className="flex min-h-full flex-col items-center justify-center gap-2 text-slate-500 dark:text-slate-400">
                <Megaphone aria-hidden="true" className="h-8 w-8 text-slate-300 dark:text-slate-600" />
                <span>{hasActiveFilters ? '未找到符合条件的广告' : '暂无广告'}</span>
              </div>}
            </div>
          )}
        </div>
        {!listError && <div role="region" aria-label="广告列表分页"
          className={`shrink-0 overflow-y-auto${compact ? ' [&>.vben-card-footer]:gap-1 [&>.vben-card-footer]:py-1' : ''}`}
          style={height ? { maxHeight: pagerHeight } : undefined}>
          <Pager page={page} pageSize={pageSize} total={total} loading={loading}
            onPageChange={setPage} onPageSizeChange={(size) => { setPageSize(size); setPage(1) }} />
        </div>}
      </motion.div>

      {/* 编辑弹窗 */}
      {editAd && (
        <AdvertisementFormModal title="编辑广告" token={token}
          fields={{
            title: { value: formTitle, onChange: setFormTitle }, content: { value: formContent, onChange: setFormContent },
            link: { value: formLink, onChange: setFormLink }, image: { value: formImageUrl, onChange: setFormImageUrl },
            type: { value: formAdType, onChange: setFormAdType },
          }} typeOptions={adTypeOptions} typesLoading={typesLoading} typesError={typesError} extraLoading={statusesLoading}
          allowSaveWithTypesError onReloadTypes={reloadTypes}
          saveDisabled={statusSaveBlocked} saving={saving} onSave={handleSave}
          onClose={() => setEditAd(null)}>
          <div className="input-group">
            <label htmlFor="ad-review-status" className="input-label">审核状态</label>
            <select id="ad-review-status" aria-describedby="ad-review-status-hint" className="input-ios dark:[color-scheme:dark]"
              value={statusLabels.has(formStatus) ? formStatus : ''} onChange={(event) => setFormStatus(event.target.value)}
              disabled={saving || statusInputDisabled}>
              {!statusLabels.has(formStatus) && <option value="" disabled>
                {statusesLoading ? '正在加载审核状态…' : statusInputDisabled ? '审核状态暂不可选' : '请选择审核状态'}
              </option>}
              {adStatusOptions.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
            </select>
            <p id="ad-review-status-hint" className="text-xs text-slate-500 dark:text-slate-400">修改审核状态不会更改实际付款记录。</p>
            {statusesError && <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-red-600 dark:text-red-400">
              <span>{statusesError}</span>
              <span>可先保存其他字段。</span>
              <button type="button" onClick={() => void reloadStatuses()} className="btn-ios-secondary btn-sm">重新加载状态</button>
            </div>}
          </div>
          <div className="input-group"><label className="input-label">到期日期</label>
            <input type="date" value={formExpireDate} onChange={(e) => setFormExpireDate(e.target.value)} className="input-ios" /></div>
        </AdvertisementFormModal>
      )}

      {/* 图片预览 */}
      {previewImage && (
        <div className="modal-overlay">
          <div className="relative max-w-4xl max-h-[90vh] p-2">
            <button
              onClick={() => setPreviewImage(null)}
              className="absolute -top-2 -right-2 z-10 p-1.5 bg-white dark:bg-gray-800 rounded-full shadow-lg hover:bg-gray-100 dark:hover:bg-gray-700"
              title="关闭"
            >
              <X className="w-5 h-5 text-gray-700 dark:text-gray-200" />
            </button>
            <img src={backendMediaUrl(previewImage)} alt="" className="max-w-full max-h-full object-contain rounded-lg" />
          </div>
        </div>
      )}

      {/* 删除确认 */}
      <ConfirmModal
        isOpen={deleteConfirm.open}
        title="删除确认"
        message="确定要删除这条广告吗？"
        confirmText="删除"
        cancelText="取消"
        type="danger"
        loading={deleting}
        onConfirm={() => deleteConfirm.ad && handleDelete(deleteConfirm.ad)}
        onCancel={() => setDeleteConfirm({ open: false, ad: null })}
      />
    </div>
  )
}
