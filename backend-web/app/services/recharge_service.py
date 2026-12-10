"""
充值服务

功能：
1. 委托支付结账服务创建充值订单并处理异步回调
2. 管理员手动调整用户余额和用户续期
3. 查询充值订单状态
"""
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Dict, Optional

from dateutil.relativedelta import relativedelta
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.login_session_service import AdminWriteAuthorization
from common.db.shared_row_lock import lock_exclusive_read
from common.models.fund_flow import FundFlow, FundFlowScene
from common.models.recharge_order import RechargeOrder
from common.models.system_setting import SystemSetting
from common.models.user import User, UserStatus
from common.models.user_setting import UserSetting
from app.services.payment_checkout_service import PaymentCheckoutService
from common.utils.time_utils import get_beijing_now_naive, safe_isoformat
logger = logging.getLogger(__name__)

# 续期单价的系统设置 key
RENEW_MONTH_PRICE_KEY = 'user.renew_month_price'
# 续期最大月数（一次性续期上限，防止误操作或溢出）
MAX_RENEW_MONTHS = 120
RECHARGE_PAYMENT_TIMEOUT = timedelta(minutes=30)

# 余额在 user_settings 中的 key
BALANCE_KEY = 'balance'


class RechargeService:
    """充值服务类"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_recharge_order(self, user_id: int, amount: str, pay_type: str | None = None) -> Dict[str, Any]:
        """按当前启用渠道创建充值订单。"""
        return await PaymentCheckoutService(self.session).create_recharge_order(user_id, amount, pay_type)

    async def handle_alipay_notify(self, notify_data: Dict[str, Any]) -> bool:
        """委托支付结账服务处理支付宝异步通知。"""
        return await PaymentCheckoutService(self.session).handle_alipay_notify(notify_data)

    async def handle_zzcode_notify(self, notify_data: dict[str, str]) -> bool:
        """委托支付结账服务处理码支付异步通知。"""
        return await PaymentCheckoutService(self.session).handle_zzcode_notify(notify_data)

    async def manual_recharge(
        self,
        admin_user_id: int,
        target_user_id: int,
        amount: str,
        remark: str = '',
        *,
        authenticated_admin: User | None = None,
    ) -> Dict[str, Any]:
        """管理员手动调整用户余额（正数充值 / 负数扣减），加锁防并发

        复用与支付宝充值一致的加锁改余额 + 写流水模式：
        事务内重新确认管理员 -> 锁定目标用户及 balance 行 -> 计算 balance_before/after ->
        upsert UserSetting -> 插入 FundFlow -> commit。

        与支付宝充值的差异：
        - 金额允许为负（扣减），FundFlow.amount 存绝对值，方向靠 type 区分
          （正=income，负=expense）。
        - 不允许扣成负余额：balance_after < 0 直接拒绝。
        - description 不含"充值"字样，避免触发提现风控的"充值订单核验"
          （见 withdraw_risk_check.py，其按 '充值' in description 匹配充值订单）。

        Args:
            admin_user_id: 操作管理员ID，必须与后端认证对象一致，不作为独立授权依据
            target_user_id: 目标用户ID
            amount: 调整金额字符串，正数为充值，负数为扣减
            remark: 备注（可选）
            authenticated_admin: 后端认证的管理员，事务内重新核对会话、角色与启用状态

        Returns:
            {'success': bool, 'message': str, 'data': {...}}
        """
        if authenticated_admin is None or authenticated_admin.id != admin_user_id:
            raise HTTPException(status_code=403, detail='余额调整需要当前管理员权限')
        admin_user_id = await AdminWriteAuthorization(self.session, authenticated_admin).lock_current()

        # 不设置金额业务上限；拒绝非有限数、零金额及无法按分精确表示的金额。
        try:
            amt = Decimal(amount)
        except (InvalidOperation, TypeError, ValueError):
            return {'success': False, 'message': '金额格式不正确'}
        if not amt.is_finite():
            return {'success': False, 'message': '金额格式不正确'}
        if amt == 0:
            return {'success': False, 'message': '调整金额不能为0'}
        if amt.as_tuple().exponent < -2:
            return {'success': False, 'message': '调整金额最多保留两位小数'}
        # 现有资金流水字段有实际存储容量，禁止数据库静默截断金额；不改表结构。
        if max(amt.adjusted() + 1, 1) + 3 > FundFlow.__table__.c.amount.type.length:
            return {'success': False, 'message': '调整金额超出资金流水存储容量，无法完整保存'}
        amount_text = format(amt, '.2f')
        if len(amount_text.lstrip('-')) > FundFlow.__table__.c.amount.type.length:
            return {'success': False, 'message': '调整金额超出资金流水存储容量，无法完整保存'}
        if len(remark) > 200:
            return {'success': False, 'message': '备注不能超过200个字符'}

        # 用户行锁覆盖余额记录尚不存在的情况，并防止目标删除后仍写入资金流水。
        target_stmt = lock_exclusive_read(
            select(User).where(User.id == target_user_id).execution_options(populate_existing=True),
            self.session,
        )
        target = (await self.session.execute(target_stmt)).scalar_one_or_none()
        if target is None or target.status == UserStatus.DELETED:
            return {'success': False, 'message': '用户不存在或已删除'}

        # SELECT ... FOR UPDATE 锁定目标用户余额行，防止并发
        lock_stmt = select(UserSetting).where(
            UserSetting.user_id == target_user_id,
            UserSetting.key == BALANCE_KEY,
        ).with_for_update().execution_options(populate_existing=True)
        result = await self.session.execute(lock_stmt)
        balance_setting = result.scalar_one_or_none()

        try:
            balance_before = Decimal(balance_setting.value) if balance_setting else Decimal('0')
        except (InvalidOperation, TypeError, ValueError):
            return {'success': False, 'message': '账户余额数据异常，请先核对'}
        if not balance_before.is_finite():
            return {'success': False, 'message': '账户余额数据异常，请先核对'}
        capacity = FundFlow.__table__.c.balance_before.type.length
        if balance_before.adjusted() + 1 > capacity or balance_before.as_tuple().exponent < -capacity:
            return {'success': False, 'message': '账户余额超出资金流水存储容量，无法完整保存'}
        with localcontext() as context:
            # 根据真实金额位数提高精度，避免默认 28 位精度舍入大额余额。
            context.prec = max(28, max(balance_before.adjusted(), amt.adjusted(), 0)
                               - min(balance_before.as_tuple().exponent, amt.as_tuple().exponent, -2) + 3)
            balance_after = balance_before + amt
        balance_before_text = format(balance_before, 'f')
        balance_after_text = format(balance_after, 'f')
        if (len(balance_before_text) > FundFlow.__table__.c.balance_before.type.length
                or len(balance_after_text) > FundFlow.__table__.c.balance_after.type.length):
            return {'success': False, 'message': '账户余额超出资金流水存储容量，无法完整保存'}

        # 不允许扣成负余额
        if balance_after < 0:
            return {
                'success': False,
                'message': f'当前余额 ¥{balance_before:.2f}，扣减 ¥{amount_text.lstrip("-")} 后将为负，操作被拒绝',
            }

        # upsert 余额
        if balance_setting:
            balance_setting.value = balance_after_text
        else:
            balance_setting = UserSetting(
                user_id=target_user_id,
                key=BALANCE_KEY,
                value=balance_after_text,
                description='用户余额',
            )
            self.session.add(balance_setting)

        # 写流水：金额存绝对值，方向靠 type 区分；description 不含"充值"字样
        direction = '增加' if amt > 0 else '扣减'
        flow_type = 'income' if amt > 0 else 'expense'
        desc = f'管理员手动调整余额（{direction}），操作人ID: {admin_user_id}'
        if remark:
            # 净化备注中的"充值"字样：手动调整流水一旦含"充值"会被提现风控
            # （withdraw_risk_check._check_recharge_flows 按 '充值' in description 匹配）
            # 当作充值流水核验，进而因找不到对应充值订单而误报。
            safe_remark = remark.replace('充值', '入账')
            desc += f'，备注: {safe_remark}'
        flow = FundFlow(
            user_id=target_user_id,
            scene=FundFlowScene.ADMIN_ADJUSTMENT.value,
            type=flow_type,
            amount=amount_text.lstrip('-'),
            balance_before=balance_before_text,
            balance_after=balance_after_text,
            description=desc,
        )
        self.session.add(flow)

        await self.session.commit()
        logger.info(
            f"管理员手动调整余额: 操作人={admin_user_id}, 目标用户={target_user_id}, "
            f"调整={amt}, 余额: {balance_before} -> {balance_after}"
        )
        return {
            'success': True,
            'message': '余额调整成功',
            'data': {
                'balance_before': f'{balance_before:.2f}',
                'balance_after': f'{balance_after:.2f}',
                'amount': f'{amt:.2f}',
            },
        }

    async def renew_membership(
        self, user_id: int, months: int
    ) -> Dict[str, Any]:
        """用户续期：扣减余额并延长到期日（基于余额行锁防并发）

        复用与充值一致的加锁改余额 + 写流水模式：
        SELECT ... FOR UPDATE 锁定 balance 行 -> 校验余额充足 ->
        扣减余额 + 写 FundFlow(expense) -> 延长 User.expire_at -> commit。

        到期日延长规则：
        - 未到期用户（expire_at 存在且晚于当前时间）：在原到期日基础上加 months 个月
        - 已到期 / 从未设置到期日的用户：从当前时间开始加 months 个月

        Args:
            user_id: 用户ID
            months: 续期月数（1 ~ MAX_RENEW_MONTHS）

        Returns:
            {'success': bool, 'message': str, 'data': {...}}
        """
        # 校验月数
        if not isinstance(months, int) or months <= 0:
            return {'success': False, 'message': '续期月数必须为正整数'}
        if months > MAX_RENEW_MONTHS:
            return {'success': False, 'message': f'单次续期不能超过{MAX_RENEW_MONTHS}个月'}

        # 读取续期单价
        price_stmt = select(SystemSetting.value).where(
            SystemSetting.key == RENEW_MONTH_PRICE_KEY
        )
        price_raw = (await self.session.execute(price_stmt)).scalar_one_or_none()
        price_text = str(price_raw or '').strip()
        if not price_text:
            return {'success': False, 'message': '续期功能未开放，请联系管理员配置续期单价'}
        try:
            unit_price = Decimal(price_text)
        except (InvalidOperation, ValueError):
            return {'success': False, 'message': '续期单价配置有误，请联系管理员'}
        if unit_price <= 0:
            return {'success': False, 'message': '续期单价配置有误，请联系管理员'}

        total = unit_price * months

        # SELECT ... FOR UPDATE 锁定用户余额行，防止并发
        lock_stmt = select(UserSetting).where(
            UserSetting.user_id == user_id,
            UserSetting.key == BALANCE_KEY,
        ).with_for_update()
        balance_setting = (await self.session.execute(lock_stmt)).scalar_one_or_none()

        if balance_setting:
            balance_before = Decimal(balance_setting.value or '0')
        else:
            balance_before = Decimal('0')

        # 余额不足直接拒绝
        if balance_before < total:
            return {
                'success': False,
                'message': f'余额不足，续期 {months} 个月需 ¥{total:.2f}，当前余额 ¥{balance_before:.2f}',
            }

        balance_after = balance_before - total

        # upsert 余额
        if balance_setting:
            balance_setting.value = str(balance_after)
        else:
            balance_setting = UserSetting(
                user_id=user_id,
                key=BALANCE_KEY,
                value=str(balance_after),
                description='用户余额',
            )
            self.session.add(balance_setting)

        # 写流水：续期为支出，金额存绝对值
        flow = FundFlow(
            user_id=user_id,
            scene=FundFlowScene.MEMBERSHIP_RENEWAL.value,
            type='expense',
            amount=str(total),
            balance_before=str(balance_before),
            balance_after=str(balance_after),
            description=f'账户续期 {months} 个月（单价 ¥{unit_price:.2f}/月）',
        )
        self.session.add(flow)

        # 延长到期日
        user = await self.session.get(User, user_id)
        if not user:
            await self.session.rollback()
            return {'success': False, 'message': '用户不存在'}

        now = get_beijing_now_naive()
        # 未到期则从原到期日累加，已到期 / 无到期日则从当前时间累加
        if user.expire_at and user.expire_at > now:
            base_time = user.expire_at
        else:
            base_time = now
        new_expire_at = base_time + relativedelta(months=months)
        user.expire_at = new_expire_at

        await self.session.commit()
        logger.info(
            f"用户续期成功: 用户={user_id}, 月数={months}, 扣减={total}, "
            f"余额: {balance_before} -> {balance_after}, 到期日 -> {new_expire_at}"
        )
        return {
            'success': True,
            'message': f'续期成功，已延长 {months} 个月',
            'data': {
                'months': months,
                'unit_price': f'{unit_price:.2f}',
                'total': f'{total:.2f}',
                'balance_before': f'{balance_before:.2f}',
                'balance_after': f'{balance_after:.2f}',
                'expire_at': safe_isoformat(new_expire_at),
            },
        }

    async def get_order_status(
        self, order_no: str, user_id: int
    ) -> Optional[Dict[str, Any]]:
        """查询充值订单状态

        Args:
            order_no: 订单号
            user_id: 用户ID

        Returns:
            订单信息字典
        """
        stmt = select(RechargeOrder).where(
            RechargeOrder.order_no == order_no,
            RechargeOrder.user_id == user_id,
            RechargeOrder.order_type == 'recharge',
        ).with_for_update().execution_options(populate_existing=True)
        result = await self.session.execute(stmt)
        order = result.scalar_one_or_none()

        if not order:
            return None

        if (
            order.status == 'pending'
            and order.created_at
            and order.created_at + RECHARGE_PAYMENT_TIMEOUT <= get_beijing_now_naive()
        ):
            order.status = 'expired'
            await self.session.commit()

        return {
            'order_id': order.id,
            'order_no': order.order_no,
            'amount': order.amount,
            'status': order.status,
            'trade_no': order.trade_no,
            'paid_at': safe_isoformat(order.paid_at),
            'created_at': safe_isoformat(order.created_at),
        }
