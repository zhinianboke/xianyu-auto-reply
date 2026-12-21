"""广告管理、申请、类型字典、费用计算与按展示位置读取的统一服务。"""
from __future__ import annotations

from datetime import date

from dateutil.relativedelta import relativedelta
from loguru import logger
from sqlalchemy import desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.advertisement import AdvertisementAdminUpdate
from app.services.advertisement_db import retry_ad_read
from app.services.advertisement_orders import (
    AD_PAYMENT_ALREADY_PAID,
    AD_PAYMENT_LEGACY_REVIEW_REQUIRED,
    paid_payment_ids,
    payment_locked_ids,
    unsettled_payment_ids,
)
from app.services.login_session_service import AdminWriteAuthorization
from app.services.remote_content_service import fetch_remote_public_ads, is_remote_fetch_request
from common.models.advertisement import Advertisement, AdStatus, AdType
from common.models.data_dictionary import XYDataDictionary
from common.models.system_setting import SystemSetting
from common.models.user import User
from common.schemas.common import ApiResponse
from common.services.advertisement_types import AD_STATUS_DICTIONARY, AD_TYPE_DICTIONARY, get_placement_types, parse_ad_price
from common.utils.pagination import execute_paginated_with_filters
from common.utils.text_utils import escape_xss
from common.utils.time_utils import get_beijing_now_naive, safe_isoformat
from common.db.query_conditions import not_deleted


class AdvertisementService:
    """广告服务，接收请求会话，不创建数据库连接池。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @staticmethod
    def _prepare_title(title: str | None, *, current: str | None = None) -> str:
        """校验并转义新标题；已存的相同标题不重复转义。"""
        title = (title or "").strip()
        if not title:
            raise ValueError("广告标题不能为空")
        safe_title = title if title == current else (escape_xss(title) or "")
        if len(safe_title) > 200:
            raise ValueError("广告标题过长，转义后不能超过200个字符，请缩短标题或减少特殊字符")
        return safe_title

    @staticmethod
    def _prepare_content(content: str | None, *, current: str | None = None) -> str | None:
        """校验正文转义后的存储长度；已存的相同正文原样保留。"""
        safe_content = content if content == current else escape_xss(content)
        if safe_content and len(safe_content.encode("utf-8")) > 65535:
            raise ValueError("广告正文过长，请缩短内容")
        return safe_content

    @staticmethod
    def _validate_addresses(link: str | None, image_url: str | None) -> None:
        """校验待写入的广告链接和图片地址长度。"""
        if any(value and len(value) > 500 for value in (link, image_url)):
            raise ValueError("广告链接和图片地址不能超过500个字符")

    @retry_ad_read
    async def get_types(self) -> ApiResponse:
        """从数据字典读取四类广告的中文名称及费用键。"""
        rows = (await self.session.execute(select(XYDataDictionary).where(
            XYDataDictionary.dict_type == AD_TYPE_DICTIONARY,
            XYDataDictionary.enabled == 1,
            XYDataDictionary.dict_value.in_([item.value for item in AdType]),
        ).order_by(XYDataDictionary.sort_order))).scalars().all()
        if len(rows) != len(AdType):
            return ApiResponse(success=False, code=40001, message="广告类型字典未初始化完整，请联系管理员")
        return ApiResponse(success=True, data=[{
            "value": row.dict_value, "label": row.dict_label, "price_key": f"ad_price.{row.dict_value}",
        } for row in rows])

    @retry_ad_read
    async def get_statuses(self) -> ApiResponse:
        """返回全部有效业务状态；字典提供中文名称和排序，不按广告当前状态过滤。"""
        valid_values = {item.value for item in AdStatus}
        rows = (await self.session.execute(select(XYDataDictionary.dict_value, XYDataDictionary.dict_label).where(
            XYDataDictionary.dict_type == AD_STATUS_DICTIONARY, XYDataDictionary.dict_value.in_(valid_values),
        ).order_by(XYDataDictionary.sort_order, XYDataDictionary.id))).all()
        if valid_values != {value for value, label in rows if label and label.strip()}:
            return ApiResponse(success=False, code=40001, message="广告审核状态字典未初始化完整，请联系管理员")
        return ApiResponse(success=True, message="审核状态查询成功", data=[
            {"value": value, "label": label} for value, label in rows
        ])

    async def _labels(self) -> dict[str, str]:
        """批量读取类型中文名称，避免列表逐行查询。"""
        result = await self.session.execute(select(XYDataDictionary.dict_value, XYDataDictionary.dict_label).where(
            XYDataDictionary.dict_type == AD_TYPE_DICTIONARY,
        ))
        return dict(result.all())

    @staticmethod
    def serialize(ad: Advertisement, labels: dict[str, str]) -> dict:
        """返回广告数据和字典中文名称，保持原有接口字段兼容。"""
        return {
            "id": ad.id, "user_id": ad.user_id, "title": ad.title, "content": ad.content,
            "link": ad.link, "expire_date": safe_isoformat(ad.expire_date), "image_url": ad.image_url,
            "ad_type": ad.ad_type.value, "ad_type_label": labels.get(ad.ad_type.value, ad.ad_type.value),
            "months": ad.months, "total_amount": ad.total_amount, "status": ad.status.value,
            "source": "local", "created_at": safe_isoformat(ad.created_at), "updated_at": safe_isoformat(ad.updated_at),
        }

    @staticmethod
    def _unexpired_condition():
        """返回北京时间尚未到期的广告条件；到期当天及未设置到期日均有效。"""
        return or_(Advertisement.expire_date >= get_beijing_now_naive().date(), Advertisement.expire_date.is_(None))

    @retry_ad_read
    async def get_public(self, placement: str, user_agent: str | None) -> ApiResponse:
        """仅查询指定位置已复核、未删除且未过期的广告，再合并相同位置的官方广告。"""
        try:
            carousel_type, text_type = get_placement_types(placement)
        except ValueError as exc:
            return ApiResponse(success=False, code=40001, message=str(exc))
        ads = (await self.session.execute(select(Advertisement).where(
            not_deleted(Advertisement), Advertisement.status == AdStatus.APPROVED,
            Advertisement.ad_type.in_((carousel_type, text_type)),
            self._unexpired_condition(),
        ).order_by(desc(Advertisement.created_at)))).scalars().all()
        labels = await self._labels()
        groups: dict[str, list[dict]] = {"carousel": [], "text": []}
        dedup_keys = set()
        for ad in ads:
            group = "carousel" if ad.ad_type == carousel_type else "text"
            groups[group].append(self.serialize(ad, labels))
            dedup_keys.add((ad.title, ad.link))
        if not is_remote_fetch_request(user_agent):
            remote = await fetch_remote_public_ads(local_dedup_keys=dedup_keys, placement=placement)
            for group in groups:
                groups[group].extend(remote.get(group, []))
        logger.info("公开广告查询完成：placement={} carousel={} text={}", placement, len(groups["carousel"]), len(groups["text"]))
        return ApiResponse(success=True, data=groups)

    @retry_ad_read
    async def get_prices(self) -> ApiResponse:
        """一次查询四类单月费用；未配置返回空值，禁止用零价格掩盖缺失配置。"""
        keys = [f"ad_price.{item.value}" for item in AdType]
        result = await self.session.execute(select(SystemSetting.key, SystemSetting.value).where(SystemSetting.key.in_(keys)))
        values = dict(result.all())
        return ApiResponse(success=True, data={item.value: values.get(f"ad_price.{item.value}", "") or "" for item in AdType})

    @retry_ad_read
    async def list_ads(self, page: int, page_size: int, *, user_id: int | None = None,
        status: str | None = None, ad_type: str | None = None, user_keyword: str = "",
        unexpired_only: bool = False) -> ApiResponse:
        """按到期日降序分页查询广告，管理员附真实申请用户信息，个人列表保留用户隔离。

        Args:
            page/page_size: 页码和每页条数。
            user_id: 个人查询的当前用户ID；管理员查询不传入。
            status/ad_type: 审核状态与广告类型，空值不筛选。
            user_keyword: 用户名或邮箱的字面包含查询，忽略首尾空格和大小写。
            unexpired_only: 仅查询到期日不早于北京时间今天或未设置到期日的广告。
        Returns:
            统一业务响应，含当前页广告、总数和分页参数。
        """
        filters = [not_deleted(Advertisement)]
        if user_id is not None:
            filters.append(Advertisement.user_id == user_id)
        keyword = user_keyword.strip()
        if keyword:
            matching_users = select(User.id).where(or_(
                User.username.icontains(keyword, autoescape=True),
                User.email.icontains(keyword, autoescape=True),
            ))
            filters.append(Advertisement.user_id.in_(matching_users))
        if unexpired_only:
            filters.append(self._unexpired_condition())
        try:
            if status:
                filters.append(Advertisement.status == AdStatus(status))
            if ad_type:
                filters.append(Advertisement.ad_type == AdType(ad_type))
        except ValueError:
            return ApiResponse(success=False, code=40001, message="广告筛选类型或状态无效")
        ads, total = await execute_paginated_with_filters(self.session, Advertisement, filters=filters,
            order_by=[desc(Advertisement.expire_date), desc(Advertisement.created_at), desc(Advertisement.id)],
            page=page, page_size=page_size)
        labels = await self._labels()
        items = [self.serialize(ad, labels) for ad in ads]
        if user_id is None and ads:
            # 只批量读取当前页用户的展示字段，不载入密码等敏感字段，不逐行查询。
            users = {row.id: row for row in (await self.session.execute(
                select(User.id, User.username, User.email).where(User.id.in_({ad.user_id for ad in ads}))
            )).all()}
            for ad, item in zip(ads, items, strict=True):
                user = users.get(ad.user_id)
                item.update({"username": user.username if user else None, "email": user.email if user else None})
        if user_id is not None:
            locked = await payment_locked_ids(self.session, [ad.id for ad in ads])
            paid = await paid_payment_ids(self.session, [ad.id for ad in ads if ad.status == AdStatus.UNPAID and ad.id in locked],
                user_id=user_id)
            for ad, item in zip(ads, items, strict=True):
                item["can_edit"] = ad.status != AdStatus.APPROVED and ad.id not in locked and ad.legacy_payment_pending is not False
                if ad.status == AdStatus.UNPAID:
                    if ad.id in paid:
                        item["payment_block_reason"] = AD_PAYMENT_ALREADY_PAID
                    elif ad.legacy_payment_pending is False:
                        item["payment_block_reason"] = AD_PAYMENT_LEGACY_REVIEW_REQUIRED
        return ApiResponse(success=True, data={"items": items, "total": total, "page": page, "page_size": page_size})

    async def _get_ad(self, ad_id: int, user_id: int | None = None) -> Advertisement | None:
        """锁定待修改广告，普通用户必须匹配申请用户，软删除广告不可再操作。"""
        statement = select(Advertisement).where(Advertisement.id == ad_id, not_deleted(Advertisement))
        if user_id is not None:
            statement = statement.where(Advertisement.user_id == user_id)
        return (await self.session.execute(statement.with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()

    async def approve(self, ad_id: int, approved: bool, *, actor: User) -> ApiResponse:
        """管理员复核或取消复核广告，锁内复核权限，不修改类型及费用。"""
        authorization = AdminWriteAuthorization(self.session, actor)
        ad = await self._get_ad(ad_id)
        if not ad:
            return ApiResponse(success=False, code=40001, message="广告不存在")
        if approved and ad.status != AdStatus.PENDING:
            message = "待付款广告不能复核，请先完成付款" if ad.status == AdStatus.UNPAID else "该广告当前不是待复核状态"
            return ApiResponse(success=False, code=40001, message=message)
        if not approved and ad.status != AdStatus.APPROVED:
            message = "待付款广告不能取消复核，请先完成付款" if ad.status == AdStatus.UNPAID else "该广告当前不是已复核状态"
            return ApiResponse(success=False, code=40001, message=message)
        await authorization.lock_current()
        ad.status = AdStatus.APPROVED if approved else AdStatus.PENDING
        await self.session.commit()
        return ApiResponse(success=True, message="复核成功" if approved else "已取消复核")

    async def delete(self, ad_id: int, user_id: int | None = None) -> ApiResponse:
        """软删除广告；存在尚未结算的付款订单时拒绝，避免付款后广告无法生效。"""
        ad = await self._get_ad(ad_id, user_id)
        if not ad:
            return ApiResponse(success=False, code=40001, message="广告不存在或无权删除")
        if await unsettled_payment_ids(self.session, [ad.id], lock=True):
            return ApiResponse(success=False, code=40001, message="广告已有支付订单，不能删除；如已付款请等待支付结果，未付款请联系管理员处理")
        ad.is_deleted = True
        await self.session.commit()
        logger.info("广告软删除完成：ad_id={} user_id={}", ad_id, user_id)
        return ApiResponse(success=True, message="删除成功")

    async def update_admin(self, ad_id: int, payload: AdvertisementAdminUpdate, *, actor: User) -> ApiResponse:
        """在管理员写事务中校验并应用指定字段；审核状态不改变实际付款记录。"""
        fields = payload.model_fields_set
        if not fields:
            return ApiResponse(success=False, code=40001, message="请提交需要修改的广告字段")
        try:
            selected_type = AdType(payload.ad_type) if "ad_type" in fields else None
            selected_status = AdStatus(payload.status) if "status" in fields else None
            selected_date = date.fromisoformat(payload.expire_date) if payload.expire_date else None
        except ValueError:
            return ApiResponse(success=False, code=40001, message="广告类型、状态或日期格式无效")
        authorization = AdminWriteAuthorization(self.session, actor)
        ad = await self._get_ad(ad_id)
        if not ad:
            return ApiResponse(success=False, code=40001, message="广告不存在")
        try:
            safe_title = self._prepare_title(payload.title, current=ad.title) if "title" in fields else None
            safe_content = self._prepare_content(payload.content, current=ad.content) if "content" in fields else None
            self._validate_addresses(payload.link, payload.image_url)
        except ValueError as exc:
            return ApiResponse(success=False, code=40001, message=str(exc))
        affects_terms = (selected_type is not None and selected_type != ad.ad_type) or (
            "expire_date" in fields and selected_date != ad.expire_date)
        changes_expire_date = "expire_date" in fields and selected_date != ad.expire_date
        if affects_terms:
            # 保留广告行→订单行的锁顺序，与支付回调串行；管理员仍可修正已下单广告的展示类型和到期日期。
            await payment_locked_ids(self.session, [ad.id], lock=True)
        # 与付款结算保持同一锁顺序：先锁广告，必要时锁订单，最后复核管理员。
        admin_id = await authorization.lock_current()
        previous_status = ad.status
        if safe_title is not None:
            ad.title = safe_title
        if "content" in fields:
            ad.content = safe_content
        if "link" in fields:
            ad.link = payload.link
        if "image_url" in fields:
            ad.image_url = payload.image_url
        if selected_type is not None:
            ad.ad_type = selected_type
        if "expire_date" in fields:
            ad.expire_date = selected_date
            if changes_expire_date:
                ad.admin_expire_date_override = True
        if selected_status is not None:
            was_unpaid = previous_status == AdStatus.UNPAID
            if ad.legacy_payment_pending is None and was_unpaid != (selected_status == AdStatus.UNPAID):
                # 第一次人工跨过待付款状态时，保留旧版未关联订单原本的结算口径。
                ad.legacy_payment_pending = was_unpaid
            ad.status = selected_status
        await self.session.commit()
        if selected_status is not None and selected_status != previous_status:
            logger.info("管理员修改广告审核状态：ad_id={} admin_id={} from_status={} to_status={}",
                        ad_id, admin_id, previous_status, selected_status)
        return ApiResponse(success=True, message="修改成功")

    async def save_application(self, user_id: int, title: str, ad_type: str, months: int, *, ad_id: int | None = None,
        content: str | None = None, link: str | None = None, image_url: str | None = None) -> ApiResponse:
        """创建或编辑当前用户广告申请，按所选类型价格计算总费用。"""
        try:
            selected_type = AdType(ad_type)
        except ValueError:
            return ApiResponse(success=False, code=40001, message="无效的广告类型")
        try:
            safe_title = self._prepare_title(title)
            safe_content = self._prepare_content(content)
            self._validate_addresses(link, image_url)
        except ValueError as exc:
            return ApiResponse(success=False, code=40001, message=str(exc))
        if not 1 <= months <= 120:
            return ApiResponse(success=False, code=40001, message="购买月数必须为1至120个月")
        value = (await self.session.execute(select(SystemSetting.value).where(
            SystemSetting.key == f"ad_price.{selected_type.value}",
        ))).scalar_one_or_none()
        if not value or not value.strip():
            return ApiResponse(success=False, code=40001, message="该广告类型尚未配置价格，请联系管理员")
        try:
            price = parse_ad_price(value)
        except ValueError:
            return ApiResponse(success=False, code=40001, message="广告价格配置异常，请联系管理员")
        if price is None:
            return ApiResponse(success=False, code=40001, message="该广告类型尚未配置价格，请联系管理员")
        ad = await self._get_ad(ad_id, user_id) if ad_id is not None else Advertisement(user_id=user_id)
        if not ad:
            return ApiResponse(success=False, code=40001, message="广告不存在或无权修改")
        if ad_id is not None and ad.status == AdStatus.APPROVED:
            return ApiResponse(success=False, code=40001, message="已复核的广告禁止修改")
        if ad_id is not None and await payment_locked_ids(self.session, [ad.id], lock=True):
            return ApiResponse(success=False, code=40001, message="已生成支付订单的广告不能修改，请新建申请，避免付款信息不一致")
        if ad_id is not None and ad.legacy_payment_pending is False:
            return ApiResponse(success=False, code=40001, message=AD_PAYMENT_LEGACY_REVIEW_REQUIRED)
        ad.title, ad.content = safe_title, safe_content
        ad.link, ad.image_url, ad.ad_type = link, image_url, selected_type
        ad.months, ad.total_amount = months, f"{price * months:.2f}"
        ad.expire_date = get_beijing_now_naive().date() + relativedelta(months=months)
        ad.status = AdStatus.UNPAID
        self.session.add(ad)
        await self.session.commit()
        await self.session.refresh(ad)
        logger.info("广告申请保存完成：ad_id={} user_id={} type={} amount={}", ad.id, user_id, ad_type, ad.total_amount)
        return ApiResponse(success=True, message="修改成功" if ad_id else "提交成功", data={
            "id": ad.id, "total_amount": ad.total_amount, "expire_date": ad.expire_date.isoformat(),
        })
