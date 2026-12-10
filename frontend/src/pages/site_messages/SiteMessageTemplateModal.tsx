/** 站内信模板编辑弹窗：标题与正文两块，按 Unicode 字符计数，仅按钮关闭。 */
import { useId, useRef, useState, type FormEvent, type RefObject } from 'react'
import { Loader2, X } from 'lucide-react'
import type { SiteMessageTemplate, SiteMessageTemplateForm } from '@/api/siteMessageTemplates'
import { SiteMessageDialog } from '@/components/common/SiteMessageDialog'

interface Props {
  item: SiteMessageTemplate | null
  saving: boolean
  error: string
  trigger: RefObject<HTMLButtonElement>
  fallbackFocus: RefObject<HTMLElement>
  onSave: (data: SiteMessageTemplateForm) => void
  onClose: () => void
}

/** 展示新建/修改表单；保存期间禁用关闭和输入，中文正文完整支持2000字。 */
export function SiteMessageTemplateModal({ item, saving, error, trigger, fallbackFocus, onSave, onClose }: Props) {
  const heading = useId()
  const titleInput = useRef<HTMLInputElement>(null)
  const [title, setTitle] = useState(item?.title || '')
  const [content, setContent] = useState(item?.content || '')
  const titleLength = Array.from(title.trim()).length
  const contentLength = Array.from(content).length
  const invalid = !title.trim() || !content.trim() || titleLength > 200 || contentLength > 2000

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!saving && !invalid) onSave({ title, content })
  }

  return (
    <SiteMessageDialog labelledBy={heading} className="max-w-2xl" initialFocusRef={titleInput} returnFocusRef={trigger} fallbackFocusRef={fallbackFocus}>
      <form onSubmit={submit} aria-busy={saving}>
        <div className="modal-header">
          <h2 id={heading} className="modal-title">{item ? '修改模板' : '新建模板'}</h2>
          <button type="button" onClick={onClose} disabled={saving} className="btn-ios-ghost btn-sm" aria-label="关闭">
            <X className="h-4 w-4" />关闭
          </button>
        </div>
        <div className="modal-body space-y-5">
          <div className="input-group">
            <label htmlFor="template-title" className="input-label">标题 *</label>
            <input id="template-title" ref={titleInput} required value={title} disabled={saving}
              onChange={(event) => setTitle(event.target.value)} placeholder="请输入模板标题"
              className="input-ios" aria-describedby="template-title-count" />
            <p id="template-title-count" className={titleLength > 200 ? 'text-xs text-red-500' : 'text-xs text-slate-500 dark:text-slate-400'}>
              {titleLength}/200字
            </p>
          </div>
          <div className="input-group">
            <label htmlFor="template-content" className="input-label">正文 *</label>
            <textarea id="template-content" required value={content} disabled={saving}
              onChange={(event) => setContent(event.target.value)} placeholder="请输入站内信正文，最多2000字"
              className="input-ios h-60 resize-none" aria-describedby="template-content-count" />
            <p id="template-content-count" className={contentLength > 2000 ? 'text-xs text-red-500' : 'text-xs text-slate-500 dark:text-slate-400'}>
              {contentLength}/2000字{contentLength > 2000 ? '，正文已超出字数限制，请缩短后保存' : '，支持中文和换行'}
            </p>
          </div>
          {error && <p role="alert" className="break-words text-sm text-red-600 dark:text-red-400">{error}</p>}
        </div>
        <div className="modal-footer">
          <button type="button" onClick={onClose} disabled={saving} className="btn-ios-secondary">关闭</button>
          <button type="submit" disabled={saving || invalid} className="btn-ios-primary">
            {saving && <Loader2 className="h-4 w-4 animate-spin" />}{saving ? '保存中' : '保存'}
          </button>
        </div>
      </form>
    </SiteMessageDialog>
  )
}
