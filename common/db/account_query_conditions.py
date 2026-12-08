"""业务查询共用的账号存在性和数据归属条件。"""
from __future__ import annotations

from sqlalchemy import and_, select

from common.models.xy_account import XYAccount
from common.models.xy_catalog_item import XYCatalogItem
from common.models.xy_order import XYOrder


def catalog_account_link():
    """返回商品与账号的连接条件，要求账号主键和所属用户同时匹配。"""
    return and_(XYAccount.id == XYCatalogItem.account_pk, XYAccount.owner_id == XYCatalogItem.owner_id)


def catalog_item_has_account():
    """返回商品账号存在条件，供分页、总数和商品选择器共用。"""
    return select(XYAccount.id).where(catalog_account_link()).correlate(XYCatalogItem).exists()


def order_has_account():
    """返回订单账号存在条件；账号标识相同但归属不同的订单不匹配。"""
    return select(XYAccount.id).where(
        XYAccount.account_id == XYOrder.account_id, XYAccount.owner_id == XYOrder.owner_id,
    ).correlate(XYOrder).exists()
