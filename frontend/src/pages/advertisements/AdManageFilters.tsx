/** 广告管理筛选栏：只编辑草稿，点击查询或用户输入框回车后才应用条件。 */
import type { AdvertisementStatusOption, AdvertisementTypeOption } from '@/api/advertisements'

export interface AdManageFilterValues {
  status: string
  type: string
  userKeyword: string
  unexpiredOnly: boolean
}

interface AdManageFiltersProps {
  filters: AdManageFilterValues
  onChange: (filters: AdManageFilterValues) => void
  statusOptions: AdvertisementStatusOption[]
  typeOptions: AdvertisementTypeOption[]
  statusDisabled: boolean
  typeDisabled: boolean
  hasActiveFilters: boolean
  onSearch: () => void
  onReset: () => void
}

/** 展示申请用户、状态、类型和未到期条件，复用公共输入与下拉样式。 */
export function AdManageFilters({ filters, onChange, statusOptions, typeOptions,
  statusDisabled, typeDisabled, hasActiveFilters, onSearch, onReset }: AdManageFiltersProps) {
  return (
    <div className="flex flex-wrap items-end gap-3 sm:gap-4">
      <div className="input-group w-full sm:w-56">
        <label htmlFor="ad-applicant-query" className="input-label">申请用户</label>
        <input id="ad-applicant-query" className="input-ios" type="text" maxLength={255}
          placeholder="用户名或邮箱" value={filters.userKeyword}
          onChange={(event) => onChange({ ...filters, userKeyword: event.target.value })}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.nativeEvent.isComposing && event.keyCode !== 229) {
              event.preventDefault()
              onSearch()
            }
          }} />
      </div>
      <div className="input-group w-[calc(50%-0.375rem)] sm:w-32">
        <label htmlFor="ad-status-query" className="input-label">状态</label>
        <select id="ad-status-query" className="input-ios dark:[color-scheme:dark]" value={filters.status}
          onChange={(event) => onChange({ ...filters, status: event.target.value })} disabled={statusDisabled}>
          <option value="">全部状态</option>
          {statusOptions.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
        </select>
      </div>
      <div className="input-group w-[calc(50%-0.375rem)] sm:w-48">
        <label htmlFor="ad-type-query" className="input-label">类型</label>
        <select id="ad-type-query" className="input-ios dark:[color-scheme:dark]" value={filters.type}
          onChange={(event) => onChange({ ...filters, type: event.target.value })} disabled={typeDisabled}>
          <option value="">全部类型</option>
          {typeOptions.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
        </select>
      </div>
      <label className="checkbox-label py-2">
        <input className="checkbox-ios" type="checkbox" checked={filters.unexpiredOnly}
          onChange={(event) => onChange({ ...filters, unexpiredOnly: event.target.checked })} />
        <span>仅查询未到期</span>
      </label>
      <div className="flex items-end gap-2 ml-auto">
        <button type="button" onClick={onSearch} className="btn-ios-primary">查询</button>
        {hasActiveFilters && <button type="button" onClick={onReset}
          className="btn-ios-secondary text-red-500">重置</button>}
      </div>
    </div>
  )
}
