/** 个人设置资金操作状态：收款码上传、提现及结算查询。 */
import { useEffect, useState, useRef } from 'react'
import { uploadPaymentQrcode } from '@/api/settings'
import { createWithdraw, getSettlementRecords, getWithdrawOptions, getWithdrawPreview, type SettlementRecord } from '@/api/payment'
import { useUIStore } from '@/store/uiStore'
import { useAuthStore } from '@/store/authStore'
import { getApiErrorMessage } from '@/utils/apiError'
import { createRequestId } from '@/utils/uuid'
import type { usePersonalSettingsData } from './usePersonalSettingsData'
import { clearWithdrawalAttempt, readWithdrawalAttempt, saveWithdrawalAttempt, type WithdrawalAttempt } from './withdrawalAttempt'

type WithdrawalSession = { userId: number; revision: number }

/** 只允许原用户、原会话的回调更新提现界面。 */
function isWithdrawalSessionCurrent(session: WithdrawalSession): boolean {
  const auth = useAuthStore.getState()
  return auth.isAuthenticated && !auth.isLoggingOut && auth.user?.user_id === session.userId
    && auth.authRevision === session.revision
}

export function usePersonalFinance(settings: ReturnType<typeof usePersonalSettingsData>) {
  const { addToast } = useUIStore()
  const authRevision = useAuthStore(state => state.authRevision)
  const { balance, setBalance, paymentQrcode, paymentType, setPaymentQrcode, loadSettings } = settings
  const [showSettlementModal, setShowSettlementModal] = useState(false)
  const [settlementRecords, setSettlementRecords] = useState<SettlementRecord[]>([])
  const [settlementLoading, setSettlementLoading] = useState(false)
  const [settlementPage, setSettlementPage] = useState(1)
  const [settlementPageSize, setSettlementPageSize] = useState(20)
  const [settlementTotal, setSettlementTotal] = useState(0)
  const [settlementTotalPages, setSettlementTotalPages] = useState(0)
  const [withdrawing, setWithdrawing] = useState(false)
  const [checkingWithdrawal, setCheckingWithdrawal] = useState(false)
  const withdrawalCheckRef = useRef(false)
  const [showWithdrawModal, setShowWithdrawModal] = useState(false)
  const [withdrawAmount, setWithdrawAmount] = useState('')
  const [withdrawMinAmount, setWithdrawMinAmount] = useState('')  // 最低提现金额
  const [withdrawalSession, setWithdrawalSession] = useState<WithdrawalSession | null>(null)
  const [withdrawPreview, setWithdrawPreview] = useState<WithdrawalAttempt | null>(null)
  const [withdrawResultUnknown, setWithdrawResultUnknown] = useState(false)
  const withdrawSubmitRef = useRef(false)
  // 收款码状态
  const [showQrcodeModal, setShowQrcodeModal] = useState(false)
  const [uploadingQrcode, setUploadingQrcode] = useState(false)
  const qrcodeFileRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    setWithdrawalSession(null)
    setWithdrawPreview(null)
    setWithdrawResultUnknown(false)
    setShowWithdrawModal(false)
    setWithdrawAmount('')
  }, [authRevision])

  const loadSettlementRecords = async (page: number = 1, pageSize: number = settlementPageSize, session?: WithdrawalSession) => {
    const isCurrent = () => !session || isWithdrawalSessionCurrent(session)
    if (!isCurrent()) return
    try {
      setSettlementLoading(true)
      const result = await getSettlementRecords(page, pageSize, session?.revision)
      if (!isCurrent()) return
      if (result.success && result.data) {
        setSettlementRecords(result.data.list)
        setSettlementPage(result.data.page)
        setSettlementPageSize(result.data.page_size)
        setSettlementTotal(result.data.total)
        setSettlementTotalPages(result.data.total_pages)
      } else {
        setSettlementRecords([])
        addToast({ type: 'error', message: result.message || '加载结算记录失败' })
      }
    } catch (error: unknown) {
      if (!isCurrent()) return
      const err = error as { response?: { data?: { detail?: string; message?: string } }; message?: string }
      const errorMsg = err?.response?.data?.detail || err?.response?.data?.message || err?.message || '加载结算记录失败'
      addToast({ type: 'error', message: errorMsg })
      setSettlementRecords([])
    } finally {
      setSettlementLoading(false)
    }
  }

  const handleUploadQrcode = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    try {
      setUploadingQrcode(true)
      const result = await uploadPaymentQrcode(file, paymentType)
      if (result.success && result.data?.image_url) {
        setPaymentQrcode(result.data.image_url)
        setShowQrcodeModal(false)
        addToast({ type: 'success', message: '收款码上传成功' })
      } else {
        addToast({ type: 'error', message: result.message || '上传失败' })
      }
    } catch {
      addToast({ type: 'error', message: '上传失败' })
    } finally {
      setUploadingQrcode(false)
      e.target.value = ''
    }
  }

  /** 点击提现时先检查当前系统限制，再检查收款码并打开弹窗。 */
  const openWithdrawModal = () => {
    // 同步拦截连续触发，避免状态尚未渲染时发出多个预检并由旧响应覆盖结果。
    if (withdrawalCheckRef.current || withdrawing || showWithdrawModal) return
    const auth = useAuthStore.getState()
    if (!auth.isAuthenticated || auth.isLoggingOut || !auth.user?.user_id) {
      addToast({ type: 'error', message: '请重新登录后再提现' })
      return
    }
    const session = { userId: auth.user.user_id, revision: auth.authRevision }
    try {
      const previous = readWithdrawalAttempt(session.userId)
      if (previous) {
        setWithdrawalSession(session)
        setWithdrawPreview(previous)
        setWithdrawResultUnknown(true)
        return
      }
    } catch (error) {
      addToast({ type: 'error', message: getApiErrorMessage(error, '无法读取待确认的提现，请先核对结算记录') })
      return
    }
    withdrawalCheckRef.current = true
    setCheckingWithdrawal(true)
    void getWithdrawOptions(session.revision).then((result) => {
      if (!isWithdrawalSessionCurrent(session)) return
      if (!result.success || !result.data) {
        addToast({ type: 'warning', message: result.message || '读取提现设置失败，请稍后重试' })
        return
      }
      if (!paymentQrcode) {
        addToast({ type: 'warning', message: '请先上传收款码' })
        return
      }
      setWithdrawMinAmount(result.data.min_amount)
      setWithdrawAmount('')
      setWithdrawalSession(session)
      setShowWithdrawModal(true)
    }, (error: unknown) => {
      if (!isWithdrawalSessionCurrent(session)) return
      addToast({ type: 'error', message: getApiErrorMessage(error, '读取提现设置失败，请稍后重试') })
    }).finally(() => {
      withdrawalCheckRef.current = false
      setCheckingWithdrawal(false)
    })
  }

  const handleWithdraw = async () => {
    if (withdrawalCheckRef.current || withdrawSubmitRef.current || withdrawPreview) return
    if (!withdrawalSession || !isWithdrawalSessionCurrent(withdrawalSession)) return
    if (!paymentQrcode) {
      addToast({ type: 'warning', message: '请先上传收款码' })
      return
    }

    if (!withdrawAmount.trim()) {
      addToast({ type: 'warning', message: '请输入提现金额' })
      return
    }

    const currentBalance = Number(balance || '0')
    const amountValue = Number(withdrawAmount.trim())

    // 校验最低提现金额
    if (withdrawMinAmount) {
      const minAmt = Number(withdrawMinAmount)
      if (minAmt > 0 && amountValue < minAmt) {
        addToast({ type: 'warning', message: `提现金额不能低于最低提现金额 ¥${minAmt}` })
        return
      }
    }

    if (!Number.isFinite(amountValue) || amountValue <= 0) {
      addToast({ type: 'warning', message: '提现金额必须大于0' })
      return
    }

    if (amountValue > currentBalance) {
      addToast({ type: 'warning', message: '提现金额不能大于当前余额' })
      return
    }

    withdrawalCheckRef.current = true
    setCheckingWithdrawal(true)
    try {
      const result = await getWithdrawPreview(withdrawAmount.trim(), withdrawalSession.revision)
      if (!isWithdrawalSessionCurrent(withdrawalSession)) return
      if (!result.success || !result.data) {
        addToast({ type: 'error', message: result.message || '读取提现金额提示失败，请重试' })
        return
      }
      if (![result.data.amount, result.data.fee_rate, result.data.fee_amount, result.data.actual_amount].every(value => typeof value === 'string')) {
        addToast({ type: 'error', message: '提现金额提示不完整，请重试' })
        return
      }
      setWithdrawPreview({ ...result.data, requestId: createRequestId() })
    } catch (error) {
      if (!isWithdrawalSessionCurrent(withdrawalSession)) return
      addToast({ type: 'error', message: getApiErrorMessage(error, '读取提现金额提示失败，请重试') })
    } finally {
      withdrawalCheckRef.current = false
      setCheckingWithdrawal(false)
    }
  }

  const cancelWithdrawConfirmation = () => {
    if (withdrawSubmitRef.current) return
    setWithdrawPreview(null)
    if (withdrawResultUnknown) setShowWithdrawModal(false)
    setWithdrawResultUnknown(false)
  }

  /** 用户确认两个金额后，仍按原提现金额提交，不将预计到账金额用于扣款。 */
  const confirmWithdraw = async () => {
    if (!withdrawPreview || withdrawSubmitRef.current || !withdrawalSession
      || !isWithdrawalSessionCurrent(withdrawalSession)) return
    const { userId, revision } = withdrawalSession
    const { amount, fee_rate, requestId } = withdrawPreview
    try {
      saveWithdrawalAttempt(userId, withdrawPreview)
    } catch (error) {
      addToast({ type: 'error', message: getApiErrorMessage(error, '无法保存提现请求，本次未提交') })
      return
    }
    withdrawSubmitRef.current = true
    try {
      setWithdrawing(true)
      const result = await createWithdraw(amount, fee_rate, requestId, revision)
      if (!isWithdrawalSessionCurrent(withdrawalSession)) return
      if (!result.success && result.code !== 40001 && result.code !== 40901) {
        throw new Error(result.message || '未收到明确结果')
      }
      try {
        clearWithdrawalAttempt(userId, requestId)
      } catch {
        addToast({ type: 'warning', message: '未能清除本地提现记录，再次打开将核对同一笔申请' })
      }
      setWithdrawResultUnknown(false)
      setWithdrawPreview(null)
      if (result.success) {
        const nextBalance = result.data?.balance
        if (typeof nextBalance === 'string') {
          setBalance(nextBalance)
        }
        setWithdrawAmount('')
        setShowWithdrawModal(false)
        addToast({ type: 'success', message: result.message || '提现申请已提交，等待审核' })
        if (typeof nextBalance !== 'string' && isWithdrawalSessionCurrent(withdrawalSession)) await loadSettings()
        await loadSettlementRecords(1, settlementPageSize, withdrawalSession)
        if (isWithdrawalSessionCurrent(withdrawalSession)) setShowSettlementModal(true)
      } else {
        addToast({ type: 'error', message: result.message || '提现申请失败' })
      }
    } catch (error: unknown) {
      if (!isWithdrawalSessionCurrent(withdrawalSession)) return
      setWithdrawResultUnknown(true)
      addToast({ type: 'warning', message: `提现结果待确认，再次操作将核对原请求。${getApiErrorMessage(error, '')}` })
    } finally {
      withdrawSubmitRef.current = false
      setWithdrawing(false)
    }
  }

  const openSettlementModal = async () => {
    setShowSettlementModal(true)
    await loadSettlementRecords(1, settlementPageSize)
  }

  return {
    showSettlementModal,
    setShowSettlementModal,
    settlementRecords,
    settlementLoading,
    settlementPage,
    settlementPageSize,
    setSettlementPageSize,
    settlementTotal,
    settlementTotalPages,
    withdrawing,
    checkingWithdrawal,
    showWithdrawModal: showWithdrawModal && withdrawalSession?.revision === authRevision,
    setShowWithdrawModal,
    withdrawAmount,
    setWithdrawAmount,
    withdrawMinAmount,
    withdrawPreview: withdrawalSession?.revision === authRevision ? withdrawPreview : null,
    withdrawResultUnknown,
    confirmWithdraw,
    cancelWithdrawConfirmation,
    showQrcodeModal,
    setShowQrcodeModal,
    uploadingQrcode,
    qrcodeFileRef,
    loadSettlementRecords,
    handleUploadQrcode,
    handleWithdraw,
    openWithdrawModal,
    openSettlementModal
  }
}
