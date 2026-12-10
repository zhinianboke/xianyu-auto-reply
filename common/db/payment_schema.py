"""支付订单字段、充值待启用标记、唯一索引与数据字典的幂等启动自检。"""
from __future__ import annotations

from loguru import logger
from sqlalchemy import text

from common.db.idempotent_insert import insert_defaults
from common.models.data_dictionary import XYDataDictionary
from common.models.fund_flow import FUND_FLOW_TYPE_DICTIONARY
from common.models.payment_order_dictionary import PAYMENT_ORDER_DICTIONARIES
from common.models.recharge_order import (
    SELF_UNBLOCK_RESULT_DICT,
    UNBLOCK_ALREADY_ACTIVE,
    UNBLOCK_ENABLED,
    UNBLOCK_NOT_ALLOWED,
    UNBLOCK_NOT_FOUND,
)
from common.utils.time_utils import get_beijing_now_naive

# 付款订单管理迁移：仅补齐查询字典，保留订单结构、历史名称、排序与启用状态。
_PAYMENT_COLUMNS = (
    ("order_type", "VARCHAR(20) NOT NULL DEFAULT 'recharge' COMMENT '订单类型：recharge-余额充值，ad-广告申请付款，unblock-自助解封'"),
    ("channel", "VARCHAR(16) NOT NULL DEFAULT 'alipay' COMMENT '支付渠道：alipay-支付宝当面付，zzcode-码支付'"),
    ("pay_type", "VARCHAR(16) DEFAULT NULL COMMENT '码支付子方式：alipay/wxpay/qqpay'"),
    ("zzcode_amount_confirmed", "TINYINT(1) NOT NULL DEFAULT 0 COMMENT '码支付订单金额是否已确认'"),
    ("callback_merchant_id", "VARCHAR(128) DEFAULT NULL COMMENT '创建订单时使用的回调验签商户ID'"),
    ("callback_verify_key", "TEXT NULL COMMENT '创建订单时使用的回调验签密钥或公钥'"),
    ("pay_target_kind", "VARCHAR(16) DEFAULT NULL COMMENT '支付目标类型：qrcode/payurl/urlscheme'"),
    ("pay_url", "VARCHAR(1000) DEFAULT NULL COMMENT '支付跳转或协议链接'"),
    ("ad_id", "BIGINT DEFAULT NULL COMMENT '广告付款关联广告ID'"),
    ("ad_settled_at", "DATETIME DEFAULT NULL COMMENT '广告付款结算时间'"),
    ("unblock_username", "VARCHAR(64) DEFAULT NULL COMMENT '自助解封提交的用户名'"),
    ("unblock_email", "VARCHAR(255) DEFAULT NULL COMMENT '自助解封提交的邮箱'"),
    ("unblock_token_hash", "VARCHAR(64) DEFAULT NULL COMMENT '自助解封查询凭证哈希'"),
    ("unblock_result", "VARCHAR(32) DEFAULT NULL COMMENT '自助解封处理结果，来自数据字典'"),
    ("unblock_requested_amount", "VARCHAR(32) DEFAULT NULL COMMENT '自助解封下单时的原始配置金额'"),
    ("unblock_paid_amount", "VARCHAR(32) DEFAULT NULL COMMENT '早于下单响应的自助解封验签支付金额'"),
    ("unblock_zzcode_checkout_unknown", "TINYINT(1) NOT NULL DEFAULT 0 COMMENT '自助解封码支付下单结果是否未知：1-未知，0-未标记'"),
)


async def ensure_fund_flow_dictionary(conn) -> None:
    """启动入口幂等补齐流水类型；接收初始化连接，保留已有中文名及启用状态。"""
    now = get_beijing_now_naive()
    for sort_order, (value, label) in enumerate((
        ("income", "收入"), ("expense", "支出"), ("fee", "手续费"),
    )):
        await insert_defaults(conn, XYDataDictionary.__table__, {
            "dict_type": FUND_FLOW_TYPE_DICTIONARY, "dict_value": value,
            "dict_label": label, "sort_order": sort_order, "enabled": True,
            "created_at": now, "updated_at": now,
        }, ("dict_type", "dict_value"))


async def ensure_payment_order_dictionaries(conn) -> None:
    """统一启动入口幂等补齐付款订单字典；接收初始化连接，不覆盖历史值。"""
    now = get_beijing_now_naive()
    for dict_type, entries in PAYMENT_ORDER_DICTIONARIES.items():
        for sort_order, (value, label) in enumerate(entries.items()):
            await insert_defaults(conn, XYDataDictionary.__table__, {
                "dict_type": dict_type, "dict_value": value, "dict_label": label,
                "sort_order": sort_order, "enabled": True, "created_at": now, "updated_at": now,
            }, ("dict_type", "dict_value"))
    logger.info("付款订单查询字典自检完成，已有名称、排序及启用状态保持原样")


async def _ensure_recharge_activation_pending(conn) -> None:
    """添加充值待启用标记；旧账户保持原状态，不推断它们被停用的原因。"""
    column = (await conn.execute(text(
        "SELECT DATA_TYPE, IS_NULLABLE FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'xy_users' "
        "AND COLUMN_NAME = 'recharge_activation_pending'"
    ))).one_or_none()
    if column is None:
        await conn.execute(text(
            "ALTER TABLE xy_users ADD COLUMN recharge_activation_pending TINYINT(1) NOT NULL DEFAULT 0 "
            "COMMENT '是否因充值注册待付款启用：1-待启用，0-不适用'"
        ))
        logger.info("充值注册用户状态字段已补齐：xy_users.recharge_activation_pending")
    elif tuple(column) != ("tinyint", "NO"):
        raise RuntimeError("充值注册待启用字段结构异常，请联系管理员")


async def ensure_payment_schema(conn) -> None:
    """幂等补齐支付关键结构，无法保证回调幂等时阻止服务启动。

    Args:
        conn: 已进入启动命名锁的数据库连接。
    Returns:
        None。支付结构不完整或历史交易号冲突时抛出 RuntimeError。
    """
    table_exists = (await conn.execute(text(
        "SELECT COUNT(*) FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'xy_recharge_orders'"
    ))).scalar()
    if not table_exists:
        raise RuntimeError("充值订单表不存在，无法初始化支付功能")

    for column_name, definition in _PAYMENT_COLUMNS:
        exists = (await conn.execute(text(
            "SELECT COUNT(*) FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'xy_recharge_orders' "
            "AND COLUMN_NAME = :column_name"
        ), {"column_name": column_name})).scalar()
        if not exists:
            await conn.execute(text(
                f"ALTER TABLE xy_recharge_orders ADD COLUMN `{column_name}` {definition}"
            ))
            logger.info("支付订单字段已补齐：xy_recharge_orders.{}", column_name)

    nullable = (await conn.execute(text(
        "SELECT IS_NULLABLE FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'xy_recharge_orders' AND COLUMN_NAME = 'user_id'"
    ))).scalar()
    if nullable == "NO":
        await conn.execute(text(
            "ALTER TABLE xy_recharge_orders MODIFY COLUMN user_id BIGINT NULL "
            "COMMENT '用户ID，自助解封匿名付款可为空'"
        ))
        logger.info("支付订单支持匿名自助解封：user_id 已允许为空，历史数据保留")
    elif nullable != "YES":
        raise RuntimeError("支付订单所属用户字段缺失，请联系管理员")
    await _ensure_recharge_activation_pending(conn)
    await ensure_fund_flow_dictionary(conn)
    await ensure_payment_order_dictionaries(conn)
    token_index = (await conn.execute(text(
        "SELECT NON_UNIQUE, COLUMN_NAME FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'xy_recharge_orders' "
        "AND INDEX_NAME = 'uk_unblock_token_hash' ORDER BY SEQ_IN_INDEX"
    ))).all()
    if not token_index:
        await conn.execute(text(
            "ALTER TABLE xy_recharge_orders ADD UNIQUE KEY uk_unblock_token_hash (unblock_token_hash)"
        ))
        logger.info("自助解封查询凭证唯一索引已补齐")
    elif [tuple(row) for row in token_index] != [(0, "unblock_token_hash")]:
        raise RuntimeError("自助解封查询凭证唯一索引结构异常，请联系管理员")
    now = get_beijing_now_naive()
    for dict_type, entries in {
        SELF_UNBLOCK_RESULT_DICT: {
            UNBLOCK_ENABLED: "用户已解封",
            UNBLOCK_ALREADY_ACTIVE: "用户已经启用",
            UNBLOCK_NOT_FOUND: "未找到对应用户",
            UNBLOCK_NOT_ALLOWED: "该账号不属于充值待启用状态",
        },
    }.items():
        for sort_order, (value, label) in enumerate(entries.items()):
            await insert_defaults(conn, XYDataDictionary.__table__, {
                "dict_type": dict_type, "dict_value": value, "dict_label": label,
                "sort_order": sort_order, "enabled": True, "created_at": now, "updated_at": now,
            }, ("dict_type", "dict_value"))

    index_rows = (await conn.execute(text(
        "SELECT NON_UNIQUE, COLUMN_NAME FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'xy_recharge_orders' "
        "AND INDEX_NAME = 'uk_recharge_trade_no' ORDER BY SEQ_IN_INDEX"
    ))).all()
    if index_rows:
        if len(index_rows) != 1 or index_rows[0][0] != 0 or index_rows[0][1] != "trade_no":
            raise RuntimeError("支付交易号索引 uk_recharge_trade_no 结构异常，请人工核查数据库")
    else:
        duplicate_trade_no = (await conn.execute(text(
            "SELECT trade_no FROM xy_recharge_orders "
            "WHERE trade_no IS NOT NULL "
            "GROUP BY trade_no HAVING COUNT(*) > 1 LIMIT 1"
        ))).scalar()
        if duplicate_trade_no is not None:
            raise RuntimeError(
                f"充值订单存在重复交易号 {duplicate_trade_no!r}，请先备份并人工核查历史数据"
            )
        await conn.execute(text(
            "ALTER TABLE xy_recharge_orders "
            "ADD UNIQUE KEY uk_recharge_trade_no (trade_no)"
        ))
        logger.info("支付交易号唯一索引已补齐：uk_recharge_trade_no")

    required_columns = {"trade_no", *(name for name, _ in _PAYMENT_COLUMNS)}
    existing_columns = set((await conn.execute(text(
        "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'xy_recharge_orders'"
    ))).scalars().all())
    missing_columns = sorted(required_columns - existing_columns)
    if missing_columns:
        raise RuntimeError(f"支付订单表关键字段缺失：{', '.join(missing_columns)}")



