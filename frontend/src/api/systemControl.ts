import { invoke, isTauri } from '@tauri-apps/api/core'
import { get, post } from '@/utils/request'
import type { ApiResponse } from '@/types'

// 系统管理 - 服务重启 API 前缀
const SYSTEM_CONTROL_PREFIX = '/api/v1/system-control'

// 可重启的服务标识
export type ServiceKey = 'backend-web' | 'websocket' | 'scheduler'

// 单个服务状态
export interface ServiceStatusItem {
  key: ServiceKey
  label: string
  port: number
  online: boolean
  message?: string
  initializing?: boolean
}

// 服务状态查询响应数据
export interface ServicesStatusData {
  runtime: string
  services: ServiceStatusItem[]
}

/**
 * 查询三个服务的在线状态
 */
export const getServicesStatus = (): Promise<ApiResponse<ServicesStatusData>> => {
  return get<ApiResponse<ServicesStatusData>>(`${SYSTEM_CONTROL_PREFIX}/status`)
}

/**
 * 重启指定服务（先杀端口进程再重新启动，自动适配运行环境）
 * @param key 服务标识：backend-web / websocket / scheduler
 */
export const restartService = (key: ServiceKey): Promise<ApiResponse<{ mode: string }>> => {
  if (isTauri()) {
    return invoke<string>('restart_local_service', { serviceKey: key })
      .then((message) => ({ success: true, code: 200, message, data: { mode: 'tauri' } }))
      .catch((error: unknown): ApiResponse<{ mode: string }> => ({
        success: false,
        code: 50001,
        message: typeof error === 'string' ? error : '本机服务重启失败，请稍后重试',
      }))
  }
  return post<ApiResponse<{ mode: string }>>(`${SYSTEM_CONTROL_PREFIX}/restart/${key}`)
}
