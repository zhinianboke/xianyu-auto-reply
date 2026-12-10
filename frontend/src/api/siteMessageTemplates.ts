/** 管理员站内信模板 API：真实后端分页、新建、修改和软删除。 */
import { del, get, post, put } from '@/utils/request'
import type { ApiResponse } from '@/types'
import { isApiResponse } from '@/utils/apiResponse'

export interface SiteMessageTemplate {
  id: string
  title: string | null
  content: string | null
  created_at: string | null
  updated_at: string | null
}

export interface SiteMessageTemplateList {
  items: SiteMessageTemplate[]
  total: number
  page: number
  page_size: number
}

export interface SiteMessageTemplateForm {
  title: string
  content: string
}

const PREFIX = '/api/v1/admin/site-message-templates'

/** 校验单条真实模板；历史缺失字段允许空值，不用默认内容掩盖缺失。 */
function isTemplate(value: unknown): value is SiteMessageTemplate {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const item = value as Record<string, unknown>
  return typeof item.id === 'string' && item.id.length > 0
    && ['title', 'content', 'created_at', 'updated_at'].every((key) => item[key] === null || typeof item[key] === 'string')
}

/** 校验分页结构；异常响应明确报错，避免渲染失败或虚假空列表。 */
function isTemplateList(value: unknown): value is SiteMessageTemplateList {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const data = value as Record<string, unknown>
  return Array.isArray(data.items) && data.items.every(isTemplate)
    && Number.isSafeInteger(data.total) && Number(data.total) >= 0
    && Number.isSafeInteger(data.page) && Number(data.page) >= 1
    && Number.isSafeInteger(data.page_size) && Number(data.page_size) >= 1 && Number(data.page_size) <= 100
    && data.items.length <= Number(data.page_size) && data.items.length <= Number(data.total)
}

/** 复用统一响应检查，成功保存必须返回实际模板，失败保留后端 message。 */
function checkedResponse<T>(response: ApiResponse<T>, validate: (data: unknown) => boolean): ApiResponse<T> {
  if (!isApiResponse(response) || (response.success && !validate(response.data))) {
    throw new Error('站内信模板响应不完整或格式异常，请刷新后确认实际结果')
  }
  return response
}

/** 分页读取模板；取消信号只中止读取，不自动重试写入。 */
export function getSiteMessageTemplates(page: number, pageSize: number, signal?: AbortSignal, keyword = '') {
  return get<ApiResponse<SiteMessageTemplateList>>(PREFIX, {
    params: { page, page_size: pageSize, ...(keyword ? { keyword } : {}) }, signal,
  })
    .then((response) => checkedResponse(response, isTemplateList))
}

/** 保存新模板或指定 UUID 的现有模板。 */
export function saveSiteMessageTemplate(data: SiteMessageTemplateForm, id?: string) {
  const request = id
    ? put<ApiResponse<SiteMessageTemplate>>(`${PREFIX}/${encodeURIComponent(id)}`, data)
    : post<ApiResponse<SiteMessageTemplate>>(PREFIX, data)
  return request.then((response) => checkedResponse(response, isTemplate))
}

/** 软删除模板，保留数据库原记录。 */
export function deleteSiteMessageTemplate(id: string) {
  return del<ApiResponse>(`${PREFIX}/${encodeURIComponent(id)}`)
    .then((response) => checkedResponse(response, (data) => data === null))
}
