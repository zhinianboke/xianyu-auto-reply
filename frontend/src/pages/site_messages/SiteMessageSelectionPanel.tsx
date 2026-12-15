/** 批量站内信左右两侧共用的分页、多选与已选复核面板。 */
import { useId, useState, type FormEvent } from 'react'
import { Loader2, Search } from 'lucide-react'
import type { SiteMessageSelectionPage } from '@/api/siteMessageDispatch'
import { Loading } from '@/components/common/Loading'
import { Pager } from '@/components/common/Pager'

interface SelectionPage<T> {
  data: SiteMessageSelectionPage<T> | null
  page: number
  pageSize: number
  filters: string
  loading: boolean
  error: string
  load: (page: number, pageSize: number, keyword: string) => void
}

interface Props<T> {
  title: string
  placeholder: string
  query: SelectionPage<T>
  selected: ReadonlyMap<string, string>
  setSelected: (next: ReadonlyMap<string, string>) => void
  describe: (item: T) => { name: string; hint?: string | null }
  disabled: boolean
  selectAll?: { loading: boolean; onSelect: () => void }
}

/** 保留跨页和跨查询的勾选，条件仅在点击查询或回车后应用。 */
export function SiteMessageSelectionPanel<T extends { id: string }>({
  title, placeholder, query, selected, setSelected, describe, disabled, selectAll,
}: Props<T>) {
  const heading = useId()
  const [draft, setDraft] = useState('')
  const [showSelected, setShowSelected] = useState(false)
  const items = !query.error ? query.data?.items ?? [] : []
  const loading = query.loading || (!query.data && !query.error)
  const selectionDisabled = disabled || loading
  const allSelected = items.length > 0 && items.every((item) => selected.has(item.id))

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!selectionDisabled) query.load(1, query.pageSize, draft.trim())
  }
  const toggle = (entries: T[], checked: boolean) => {
    if (selectionDisabled) return
    const next = new Map(selected)
    for (const item of entries) {
      if (checked) next.set(item.id, describe(item).name)
      else next.delete(item.id)
    }
    setSelected(next)
  }

  return (
    <section aria-labelledby={heading} className="min-w-0 rounded-lg border border-slate-200 dark:border-slate-700">
      <div className="space-y-3 border-b border-slate-100 p-3 dark:border-slate-700">
        <div className="flex flex-wrap items-center gap-2">
          <h3 id={heading} className="font-semibold text-slate-900 dark:text-slate-100">{title}</h3>
          <span className="badge-primary">已选 {selected.size} 项</span>
          {selected.size > 0 && <div className="ml-auto flex flex-wrap gap-1">
            <button type="button" className="btn-ios-ghost btn-sm" disabled={disabled} onClick={() => setShowSelected(!showSelected)}>
              {showSelected ? '收起已选' : '查看已选'}
            </button>
            <button type="button" className="btn-ios-ghost btn-sm" disabled={disabled} onClick={() => setSelected(new Map())}>清空已选</button>
          </div>}
        </div>
        {showSelected && selected.size > 0 && (
          <ul aria-label={`${title}已选项`} className="flex max-h-32 flex-wrap gap-2 overflow-y-auto">
            {Array.from(selected, ([id, name]) => <li key={id} className="flex max-w-full items-center gap-1 rounded-md bg-slate-100 px-2 py-1 dark:bg-slate-700">
              <span className="truncate text-xs" title={name}>{name}</span>
              <button type="button" className="btn-ios-ghost btn-sm shrink-0" aria-label={`移除 ${name}`} disabled={disabled}
                onClick={() => { const next = new Map(selected); next.delete(id); setSelected(next) }}>移除</button>
            </li>)}
          </ul>
        )}
        {selectAll && <div className="flex flex-wrap items-center gap-2">
          <button type="button" className="btn-ios-secondary btn-sm" disabled={selectionDisabled} onClick={selectAll.onSelect}>
            {selectAll.loading && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
            {selectAll.loading ? '正在选择全部用户…' : '选择全部用户'}
          </button>
          <span className="text-xs text-slate-500 dark:text-slate-400">不限当前页和查询条件</span>
        </div>}
        <form onSubmit={submit} className="flex flex-wrap items-end gap-4">
          <input type="search" aria-label={`${title}关键字`} placeholder={placeholder} maxLength={200}
            value={draft} onChange={(event) => setDraft(event.target.value)} disabled={disabled} className="input-ios min-w-0 flex-1 basis-40" />
          <div className="ml-auto flex gap-2">
            <button type="submit" className="btn-ios-secondary btn-sm" disabled={selectionDisabled}><Search className="h-4 w-4" />查询</button>
            {query.filters && <button type="button" className="btn-ios-ghost btn-sm" disabled={selectionDisabled}
              onClick={() => { setDraft(''); query.load(1, query.pageSize, '') }}>重置</button>}
          </div>
        </form>
      </div>
      <div className="relative flex h-56 min-h-0 flex-col">
        <label className="flex shrink-0 items-center gap-2 px-3 py-2 text-sm text-slate-600 dark:text-slate-300">
          <input type="checkbox" checked={allSelected} disabled={selectionDisabled || !items.length}
            onChange={(event) => toggle(items, event.target.checked)} className="h-4 w-4 accent-[rgb(var(--color-primary))]" />
          全选本页
        </label>
        <ul aria-label={`${title}列表`} aria-busy={loading || selectAll?.loading} className="min-h-0 flex-1 overflow-y-auto border-t border-slate-100 dark:border-slate-700">
          {items.map((item) => {
            const { name, hint } = describe(item)
            return <li key={item.id} className="border-b border-slate-100 last:border-none dark:border-slate-700">
              <label className="flex cursor-pointer items-center gap-3 px-3 py-2 text-sm hover:bg-slate-50 dark:hover:bg-slate-700/50">
                <input type="checkbox" aria-label={`选择 ${name}`} checked={selected.has(item.id)} disabled={selectionDisabled}
                  onChange={(event) => toggle([item], event.target.checked)} className="h-4 w-4 shrink-0 accent-[rgb(var(--color-primary))]" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium text-slate-800 dark:text-slate-100" title={name}>{name}</span>
                  {hint && <span className="block truncate text-xs text-slate-500 dark:text-slate-400" title={hint}>{hint}</span>}
                </span>
              </label>
            </li>
          })}
          {query.error && <li role="alert" className="px-3 py-5 text-sm text-red-600 dark:text-red-400">
            <p>{query.error}</p>
            <button type="button" disabled={selectionDisabled} className="btn-ios-secondary btn-sm mt-2"
              onClick={() => query.load(query.page, query.pageSize, query.filters)}>重新加载</button>
          </li>}
          {!loading && !query.error && !items.length && <li className="px-3 py-8 text-center text-sm text-slate-500 dark:text-slate-400">
            {query.filters ? `没有找到符合条件的${title}` : `暂无${title}`}
          </li>}
        </ul>
        {(loading || selectAll?.loading) && <div role="status" className="absolute inset-0 flex items-center justify-center bg-white/80 dark:bg-slate-900/80">
          <Loading size="sm" text={selectAll?.loading ? '正在选择全部用户…' : `加载${title}中…`} />
        </div>}
      </div>
      <Pager page={query.page} pageSize={query.pageSize} total={query.data?.total ?? 0} loading={selectionDisabled || Boolean(query.error)}
        onPageChange={(page) => query.load(page, query.pageSize, query.filters)}
        onPageSizeChange={(size) => query.load(1, size, query.filters)} />
    </section>
  )
}
