"""资金流水场景字段和中文字典迁移，仅由 Backend-Web 统一启动自检执行。"""
from __future__ import annotations

from loguru import logger
from sqlalchemy import String, inspect, text
from sqlalchemy.engine.interfaces import ReflectedColumn
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from common.db.idempotent_insert import insert_defaults
from common.models.data_dictionary import XYDataDictionary
from common.models.fund_flow import (
    FUND_FLOW_SCENE_DICTIONARY,
    FUND_FLOW_SCENE_ITEMS,
    FUND_FLOW_TYPE_DICTIONARY,
)
from common.utils.time_utils import get_beijing_now_naive


async def ensure_fund_flow_dictionary(conn: AsyncConnection) -> None:
    """在初始化事务中补齐收支和触发场景字典，保留已有名称、排序、启用状态。

    Args:
        conn: 统一启动入口提供的连接，数据字典表已经存在。
    Returns:
        None；只插入缺项，不修改任何历史流水。
    """
    now = get_beijing_now_naive()
    dictionaries = {
        FUND_FLOW_TYPE_DICTIONARY: (("income", "收入"), ("expense", "支出"), ("fee", "手续费")),
        FUND_FLOW_SCENE_DICTIONARY: FUND_FLOW_SCENE_ITEMS,
    }
    for dict_type, items in dictionaries.items():
        for sort_order, (value, label) in enumerate(items):
            await insert_defaults(conn, XYDataDictionary.__table__, {
                "dict_type": dict_type, "dict_value": value, "dict_label": label,
                "sort_order": sort_order, "enabled": True,
                "created_at": now, "updated_at": now,
            }, ("dict_type", "dict_value"))
    logger.info("资金流水收支类型与触发场景字典自检完成，已有配置保持原样")


async def _read_scene_column(conn: AsyncConnection) -> ReflectedColumn | None:
    """从当前连接重新读取流水场景字段；尚未建列时返回 None。"""
    columns = await conn.run_sync(lambda sync_conn: inspect(sync_conn).get_columns("xy_fund_flows"))
    return next((item for item in columns if item["name"] == "scene"), None)


async def ensure_fund_flow_schema(conn: AsyncConnection) -> None:
    """幂等追加可空场景字段，兼容 MySQL 5.7/8.0 与隔离测试 SQLite。

    Args:
        conn: Backend-Web 启动锁内的 DDL 连接，资金流水表已经存在。
    Returns:
        None；旧记录保持 NULL，不推测或回填场景，迁移失败阻止启动。
    """
    column = await _read_scene_column(conn)
    if column is None:
        definition = "VARCHAR(64) NULL"
        if conn.dialect.name == "mysql":
            # 旧表追加在末尾，不要求重排物理列；前端列顺序独立控制。
            definition += " COMMENT '流水类型：资金变动触发场景字典值，历史未记录为空'"
        try:
            await conn.execute(text(f"ALTER TABLE xy_fund_flows ADD COLUMN scene {definition}"))
        except DBAPIError as exc:
            # 启动命名锁超时时允许继续自检；仅处理其他实例已完成同一建列的情况。
            if (conn.dialect.name != "mysql" or exc.connection_invalidated
                    or getattr(exc.orig, "args", ())[:1] != (1060,)):
                raise
            logger.info("资金流水场景字段已由其他实例补齐，重新核对字段结构")
        else:
            logger.info("已添加资金流水场景字段 xy_fund_flows.scene，历史记录未回填")
        column = await _read_scene_column(conn)
    if column is None or not isinstance(column["type"], String) or column["type"].length != 64 or not column["nullable"]:
        raise RuntimeError("资金流水场景字段结构异常，请核对数据库结构")
    await ensure_fund_flow_dictionary(conn)
