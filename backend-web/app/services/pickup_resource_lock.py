"""为提货只读授权配置提供共享锁，资源冲突立即退出，不自动重试发卡。"""

from sqlalchemy.sql import Select
from sqlalchemy.ext.asyncio import AsyncSession


def lock_pickup_read(statement: Select, session: AsyncSession) -> Select:
    """生成共享 NOWAIT 查询，兼容 MySQL 8、MariaDB 和 SQLite 隔离测试。"""
    dialect = session.get_bind().dialect
    if dialect.name == "mysql" and not getattr(dialect, "is_mariadb", False):
        # MySQL 8 的 NOWAIT 共享锁使用 FOR SHARE，不使用旧式 LOCK IN SHARE MODE。
        return statement.suffix_with("FOR SHARE NOWAIT", dialect="mysql")
    return statement.with_for_update(read=True, nowait=True)
