/** 用户管理：用户查询与编辑，宽表使用公共容器在内部横向滚动。 */
import { useEffect, useState } from 'react'
import { Users as UsersIcon, RefreshCw, Plus, Loader2, Pencil, Power, PowerOff, Wallet, Search, X } from 'lucide-react'
import { getUsers, deleteUser, updateUser, type AdminUserListParams, type UserRoleOption, type UserStatusOption } from '@/api/admin'
import { useUIStore } from '@/store/uiStore'
import { selectAdminUserId, useAuthStore } from '@/store/authStore'
import { Loading } from '@/components/common/Loading'
import { Pager } from '@/components/common/Pager'
import { ConfirmModal } from '@/components/common/ConfirmModal'
import { UserAnomalyCheckButton } from './UserAnomaliesModal'
import { UserFormModal } from './UserFormModal'
import { UserRechargeModal } from './UserRechargeModal'
import { UserSettlementsModal } from './UserSettlementsModal'
import { FundFlowModal } from '../personalSettings/FundFlowModal'
import { getApiErrorMessage } from '@/utils/request'
import { formatBeijingDateTime } from '@/utils/date'
import type { User, UserRole, UserStatus } from '@/types'

const statusClassMap: Record<string, string> = {
  ACTIVE: 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300',
  INACTIVE: 'bg-slate-100 text-slate-700 dark:bg-slate-700/50 dark:text-slate-300',
  SUSPENDED: 'bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300',
  DELETED: 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-300',
}

type UserFilters = Required<Omit<AdminUserListParams, 'page' | 'pageSize'>>
const EMPTY_USER_FILTERS: UserFilters = { username: '', email: '', role: '', status: '', balanceNotZero: false }

// 格式化到期日展示（后端为北京时间 naive 字符串，无需做时区转换）
const formatExpireAt = (value?: string | null): string => {
  if (!value) return '永不过期'
  return formatBeijingDateTime(value)
}

// 判断是否已到期（到期日存在且早于当前时间）
const isExpired = (value?: string | null): boolean => {
  if (!value) return false
  const time = new Date(value).getTime()
  return Number.isFinite(time) && time < Date.now()
}

export function Users() {
  const { addToast } = useUIStore()
  const { token, user: currentUser, updateUser: updateAuthUser } = useAuthStore()
  const adminUserId = useAuthStore(selectAdminUserId)
  const [loading, setLoading] = useState(true)
  const [listError, setListError] = useState('')
  const [listRevision, setListRevision] = useState(0)
  const [users, setUsers] = useState<User[]>([])

  const [currentPage, setCurrentPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [total, setTotal] = useState(0)
  const [totalBalance, setTotalBalance] = useState<string | null>(null)

  // 编辑条件与已生效条件分离，下拉选择不会发起查询，翻页保留已生效条件。
  const [searchUsername, setSearchUsername] = useState('')
  const [searchEmail, setSearchEmail] = useState('')
  const [searchRole, setSearchRole] = useState<UserRole | ''>('')
  const [searchStatus, setSearchStatus] = useState<UserStatus | ''>('')
  const [searchBalanceNotZero, setSearchBalanceNotZero] = useState(false)
  const [appliedFilters, setAppliedFilters] = useState(EMPTY_USER_FILTERS)
  const [roleOptions, setRoleOptions] = useState<UserRoleOption[]>([])
  const [statusOptions, setStatusOptions] = useState<UserStatusOption[]>([])

  const [statusConfirm, setStatusConfirm] = useState<{ open: boolean; user: User | null; action: 'enable' | 'disable' }>({ open: false, user: null, action: 'disable' })
  const [statusSubmitting, setStatusSubmitting] = useState(false)
  const [showFormModal, setShowFormModal] = useState(false)
  const [editingUser, setEditingUser] = useState<User | null>(null)
  const [rechargingUser, setRechargingUser] = useState<User | null>(null)
  const [settlementUser, setSettlementUser] = useState<User | null>(null)
  const [fundFlowUser, setFundFlowUser] = useState<User | null>(null)

  // 操作完成后只触发刷新，始终按最新已应用条件加载。
  const refreshUsers = () => setListRevision((revision) => revision + 1)

  useEffect(() => {
    if (!token || adminUserId === null) {
      setUsers([])
      setTotal(0)
      setTotalBalance(null)
      return
    }
    const controller = new AbortController()
    const { signal } = controller
    setLoading(true)
    setListError('')
    setTotalBalance(null)
    const reportFailure = (message: string) => {
      if (signal.aborted) return
      setUsers([])
      setTotal(0)
      setListError(message)
      setLoading(false)
      addToast({ type: 'error', message })
    }
    void getUsers({ page: currentPage, pageSize, ...appliedFilters }, signal).then((result) => {
      if (signal.aborted) return
      if (!result.success) {
        reportFailure(result.message || '加载用户列表失败')
        return
      }
      const lastPage = Math.max(1, Math.ceil(result.total / pageSize))
      if (currentPage > lastPage) {
        // 搜索结果缩减后，保留原筛选并查询最后一个有效页。
        setUsers([])
        setTotal(result.total)
        setCurrentPage(lastPage)
        return
      }
      setUsers(result.data)
      setTotal(result.total)
      setTotalBalance(result.total_balance ?? null)
      setRoleOptions(result.roles || [])
      setStatusOptions(result.statuses || [])
      if (!result.statuses?.length) {
        addToast({ type: 'warning', message: '用户状态选项未加载，请更新并重启后端服务' })
      }
      setLoading(false)
    }, (error: unknown) => reportFailure(getApiErrorMessage(error, '加载用户列表失败')))
    return () => controller.abort()
  }, [token, adminUserId, currentPage, pageSize, appliedFilters, listRevision, addToast])

  // 查询时一次性应用所有条件，并回到第一页。
  const handleSearch = () => {
    setAppliedFilters({ username: searchUsername.trim(), email: searchEmail.trim(),
      role: searchRole, status: searchStatus, balanceNotZero: searchBalanceNotZero })
    setCurrentPage(1)
  }

  // 重置全部查询条件并重新加载第一页。
  const handleResetSearch = () => {
    setSearchUsername('')
    setSearchEmail('')
    setSearchRole('')
    setSearchStatus('')
    setSearchBalanceNotZero(false)
    setAppliedFilters(EMPTY_USER_FILTERS)
    setCurrentPage(1)
  }

  const handleOpenCreate = () => {
    setEditingUser(null)
    setShowFormModal(true)
  }

  const handleOpenEdit = (user: User) => {
    setEditingUser(user)
    setShowFormModal(true)
  }

  const handleSaved = (user: User, mode: 'create' | 'update') => {
    setShowFormModal(false)
    setEditingUser(null)
    if (currentUser?.user_id === user.user_id) {
      updateAuthUser(user)
    }
    if (mode === 'create') setCurrentPage(1)
    refreshUsers()
  }

  const closeStatusConfirm = () => {
    setStatusConfirm({ open: false, user: null, action: 'disable' })
  }

  const handleStatusChange = async (user: User, action: 'enable' | 'disable') => {
    setStatusSubmitting(true)
    try {
      const result = action === 'enable'
        ? await updateUser(user.user_id, { status: 'ACTIVE' })
        : await deleteUser(user.user_id)
      if (!result.success) {
        addToast({ type: 'error', message: result.message || (action === 'enable' ? '启用失败' : '停用失败') })
        return
      }
      addToast({ type: 'success', message: result.message || (action === 'enable' ? '用户已启用' : '用户已停用') })
      closeStatusConfirm()
      refreshUsers()
    } catch (error) {
      addToast({ type: 'error', message: getApiErrorMessage(error, action === 'enable' ? '启用失败' : '停用失败') })
    } finally {
      setStatusSubmitting(false)
    }
  }

  const isEnableAction = statusConfirm.action === 'enable'
  const hasAppliedFilters = Object.values(appliedFilters).some(Boolean)
  const roleLabelMap = Object.fromEntries(roleOptions.map((option) => [option.value, option.label]))
  const statusLabelMap = Object.fromEntries(statusOptions.map((option) => [option.value, option.label]))

  return (
    <div className="min-w-0 space-y-4">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="page-title">用户管理</h1>
          <p className="page-description">管理系统用户账号</p>
        </div>
        <div className="flex flex-wrap gap-3">
          <button onClick={handleOpenCreate} className="btn-ios-primary">
            <Plus className="w-4 h-4" />
            添加用户
          </button>
          <UserAnomalyCheckButton />
          <button onClick={refreshUsers} disabled={loading} className="btn-ios-secondary">
            {loading ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <RefreshCw className="w-4 h-4" />
            )}
            刷新
          </button>
        </div>
      </div>

      <div className="vben-card">
        <div className="vben-card-body">
          <form
            className="flex flex-wrap items-end gap-4"
            onSubmit={(event) => {
              event.preventDefault()
              handleSearch()
            }}
          >
            <div className="input-group w-full sm:w-52">
              <label htmlFor="user-search-username" className="input-label">用户名</label>
              <input
                id="user-search-username"
                type="text"
                value={searchUsername}
                onChange={(e) => setSearchUsername(e.target.value)}
                placeholder="搜索用户名"
                className="input-ios"
              />
            </div>
            <div className="input-group w-full sm:w-52">
              <label htmlFor="user-search-email" className="input-label">邮箱</label>
              <input
                id="user-search-email"
                type="text"
                inputMode="email"
                autoComplete="off"
                maxLength={255}
                value={searchEmail}
                onChange={(event) => setSearchEmail(event.target.value)}
                placeholder="输入邮箱或部分地址"
                className="input-ios"
              />
            </div>
            <div className="input-group w-full sm:w-44">
              <label htmlFor="user-search-role" className="input-label">用户角色</label>
              <select
                id="user-search-role"
                value={searchRole}
                onChange={(event) => setSearchRole(event.target.value as UserRole | '')}
                className="input-ios"
              >
                <option value="">全部角色</option>
                {roleOptions.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
            </div>
            <div className="input-group w-full sm:w-44">
              <label htmlFor="user-search-status" className="input-label">用户状态</label>
              <select
                id="user-search-status"
                value={searchStatus}
                onChange={(event) => setSearchStatus(event.target.value as UserStatus | '')}
                className="input-ios"
              >
                <option value="">全部状态</option>
                {statusOptions.map((option) => (
                  <option key={option.value} value={option.value} disabled={!option.enabled}>{option.label}</option>
                ))}
              </select>
            </div>
            <div className="input-group w-full sm:w-44">
              <label htmlFor="user-search-balance" className="input-label">余额</label>
              <select
                id="user-search-balance"
                value={searchBalanceNotZero ? 'nonzero' : ''}
                onChange={(event) => setSearchBalanceNotZero(event.target.value === 'nonzero')}
                className="input-ios"
              >
                <option value="">全部余额</option>
                <option value="nonzero">余额不为0</option>
              </select>
            </div>
            <div className="ml-auto flex gap-3">
              <button type="submit" disabled={loading} className="btn-ios-primary">
                {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Search className="w-4 h-4" />}
                查询
              </button>
              {hasAppliedFilters && (
                <button type="button" onClick={handleResetSearch} disabled={loading} className="btn-ios-secondary">
                  <X className="w-4 h-4" />
                  重置
                </button>
              )}
            </div>
          </form>
        </div>
      </div>

      <div className="vben-card relative flex min-w-0 flex-col overflow-hidden" style={{ height: 'calc(100vh - 380px)', minHeight: '300px' }}>
        {loading && (
          <div className="absolute inset-0 z-20 flex items-center justify-center rounded-lg bg-white/80 dark:bg-slate-900/80">
            <Loading text="加载中..." />
          </div>
        )}
        <div className="vben-card-header flex-shrink-0">
          <h2 className="vben-card-title">
            <UsersIcon className="w-4 h-4" />
            用户列表
          </h2>
          <div className="flex flex-wrap items-center gap-3">
            <span className="badge-primary whitespace-nowrap">全部用户总余额：{loading ? '加载中…' : totalBalance === null ? '-' : `¥${totalBalance}`}</span>
            <span className="badge-primary whitespace-nowrap">{total} 个用户</span>
          </div>
        </div>
        <div className="table-scroll">
          <table className="table-ios min-w-[2200px] whitespace-nowrap">
            <thead className="sticky top-0 bg-white dark:bg-slate-800 z-10">
              <tr>
                <th className="min-w-[70px]">ID</th>
                <th className="min-w-[160px]">用户名</th>
                <th className="min-w-[240px]">邮箱</th>
                <th className="min-w-[150px]">手机号</th>
                <th className="min-w-[120px]">角色</th>
                <th className="min-w-[130px]">可添加账号数</th>
                <th className="min-w-[130px]">余额</th>
                <th className="min-w-[230px]">到期日</th>
                <th className="min-w-[190px]">创建时间</th>
                <th className="min-w-[190px]">最后登录时间</th>
                <th className="min-w-[100px]">状态</th>
                <th className="min-w-[500px]">操作</th>
              </tr>
            </thead>
            <tbody>
              {users.length === 0 ? (
                <tr>
                  <td colSpan={12} className="text-center py-8 text-slate-500 dark:text-slate-400">
                    <div className="flex flex-col items-center gap-2">
                      <UsersIcon className="w-12 h-12 text-slate-300 dark:text-slate-600" />
                      <p>{listError || (hasAppliedFilters ? '未找到符合查询条件的用户' : '暂无用户数据')}</p>
                    </div>
                  </td>
                </tr>
              ) : (
                users.map((user) => (
                  <tr key={user.user_id}>
                    <td className="font-medium">{user.user_id}</td>
                    <td className="font-medium text-blue-600 dark:text-blue-400">{user.username}</td>
                    <td className="text-slate-500 dark:text-slate-400">{user.email || '-'}</td>
                    <td className="text-slate-500 dark:text-slate-400">{user.phone || '-'}</td>
                    <td>
                      <span className={user.role === 'ADMIN' ? 'badge-warning' : 'badge-gray'}>
                        {roleLabelMap[user.role || (user.is_admin ? 'ADMIN' : 'MEMBER')] || '-'}
                      </span>
                    </td>
                    <td className="text-slate-500 dark:text-slate-400">{user.account_limit ?? '-'}</td>
                    <td className="font-medium text-slate-700 dark:text-slate-300 tabular-nums">¥{user.balance ?? '0.00'}</td>
                    <td className={`whitespace-nowrap text-sm ${isExpired(user.expire_at) ? 'text-red-500 font-medium' : 'text-slate-500 dark:text-slate-400'}`}>
                      {formatExpireAt(user.expire_at)}
                      {isExpired(user.expire_at) && <span className="ml-1">(已到期)</span>}
                    </td>
                    <td className="whitespace-nowrap text-sm text-slate-500 dark:text-slate-400">
                      {formatBeijingDateTime(user.created_at)}
                    </td>
                    <td className="whitespace-nowrap text-sm text-slate-500 dark:text-slate-400">
                      {formatBeijingDateTime(user.last_login_at)}
                    </td>
                    <td>
                      <span className={`inline-flex items-center rounded-full px-2.5 py-1 text-xs font-medium ${statusClassMap[user.status || 'ACTIVE'] || statusClassMap.ACTIVE}`}>
                        {statusLabelMap[user.status || ''] || '-'}
                      </span>
                    </td>
                    <td>
                      <div className="inline-flex items-center gap-2">
                        <button
                          onClick={() => handleOpenEdit(user)}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg hover:bg-blue-50 dark:hover:bg-blue-900/20 text-blue-600 dark:text-blue-400 transition-colors"
                          title="编辑"
                        >
                          <Pencil className="w-4 h-4" />
                          编辑
                        </button>
                        <button
                          onClick={() => setRechargingUser(user)}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg hover:bg-amber-50 dark:hover:bg-amber-900/20 text-amber-600 dark:text-amber-400 transition-colors"
                          title="余额调整"
                        >
                          <Wallet className="w-4 h-4" />
                          余额调整
                        </button>
                        <button type="button" className="btn-ios-secondary btn-sm whitespace-nowrap" onClick={() => setFundFlowUser(user)}>资金流水</button>
                        <button type="button" className="btn-ios-secondary btn-sm whitespace-nowrap" onClick={() => setSettlementUser(user)}>结算记录</button>
                        {user.status === 'INACTIVE' ? (
                          <button
                            onClick={() => setStatusConfirm({ open: true, user, action: 'enable' })}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg hover:bg-emerald-50 dark:hover:bg-emerald-900/20 text-emerald-600 dark:text-emerald-400 transition-colors"
                            title="启用"
                          >
                            <Power className="w-4 h-4" />
                            启用
                          </button>
                        ) : (
                          <button
                            onClick={() => setStatusConfirm({ open: true, user, action: 'disable' })}
                            disabled={user.status === 'DELETED'}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg hover:bg-red-50 dark:hover:bg-red-900/20 text-red-500 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                            title="停用"
                          >
                            <PowerOff className="w-4 h-4" />
                            停用
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        <Pager
          page={currentPage}
          pageSize={pageSize}
          total={total}
          loading={loading}
          onPageChange={setCurrentPage}
          onPageSizeChange={(size) => {
            setPageSize(size)
            setCurrentPage(1)
          }}
        />
      </div>

      <div className="vben-card">
        <div className="vben-card-body">
          <p className="text-sm text-slate-500 dark:text-slate-400">
            提示：管理员可在此页面新增、编辑、停用和启用用户账号，停用后用户将无法登录，但历史数据会保留。
          </p>
        </div>
      </div>

      {showFormModal && (
        <UserFormModal
          initial={editingUser}
          onClose={() => {
            setShowFormModal(false)
            setEditingUser(null)
          }}
          onSaved={handleSaved}
        />
      )}

      <ConfirmModal
        isOpen={statusConfirm.open}
        title={isEnableAction ? '启用确认' : '停用确认'}
        message={isEnableAction
          ? `确定要启用用户「${statusConfirm.user?.username || ''}」吗？启用后该用户可恢复登录。`
          : `确定要停用用户「${statusConfirm.user?.username || ''}」吗？停用后该用户将无法登录，但历史数据会保留。`}
        confirmText={isEnableAction ? '启用' : '停用'}
        cancelText="取消"
        type={isEnableAction ? 'info' : 'danger'}
        loading={statusSubmitting}
        onConfirm={() => statusConfirm.user && handleStatusChange(statusConfirm.user, statusConfirm.action)}
        onCancel={closeStatusConfirm}
      />

      {rechargingUser && (
        <UserRechargeModal
          user={rechargingUser}
          onClose={() => setRechargingUser(null)}
          onSuccess={() => {
            setRechargingUser(null)
            refreshUsers()
          }}
        />
      )}
      {settlementUser && <UserSettlementsModal key={settlementUser.user_id} user={settlementUser} onClose={() => setSettlementUser(null)} />}
      {fundFlowUser && <FundFlowModal key={fundFlowUser.user_id} visible user={fundFlowUser} onClose={() => setFundFlowUser(null)} />}
    </div>
  )
}
