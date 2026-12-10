/** 个人与用户管理资金流水：两类入口复用现有流水字段、分页和字典结构。 */
import { get } from '@/utils/request'
import type { FundFlow, FundFlowListResponse, FundFlowTypeOption } from './distribution'

export type { FundFlowTypeOption } from './distribution'
export interface UserFundFlow extends FundFlow { type_label: string }
export interface UserFundFlowList extends Omit<FundFlowListResponse, 'list'> {
  list: UserFundFlow[]
  types: FundFlowTypeOption[]
}
interface UserFundFlowResponse {
  success: boolean
  code: number
  message: string
  data: UserFundFlowList | null
}

const getScopedFundFlows = (path: string, page: number, pageSize: number, flowType: string, description: string, scene: string) =>
  get<UserFundFlowResponse>(path, {
    params: { page, page_size: pageSize, type: flowType, description: description.trim(), scene },
  })

/** 后端按当前会话确定用户；个人入口不传目标编号。 */
export const getMyFundFlows = (page: number, pageSize: number, flowType: string, description: string, scene: string = '') =>
  getScopedFundFlows('/api/v1/users/me/fund-flows', page, pageSize, flowType, description, scene)

/** 后端独立校验管理员权限；目标用户由路径精确指定。 */
export const getUserFundFlows = (userId: number, page: number, pageSize: number, flowType: string, description: string, scene: string = '') =>
  getScopedFundFlows(`/api/v1/admin/users/${userId}/fund-flows`, page, pageSize, flowType, description, scene)
