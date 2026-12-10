"""数据库共享锁：以当前已提交的记录校验业务授权，锁冲突立即退出。"""

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select


def lock_shared_read(statement: Select, session: AsyncSession) -> Select:
    """为指定会话的查询添加共享 NOWAIT 行锁，保留 SQLite 的隔离测试兼容。"""
    dialect = session.get_bind().dialect
    if dialect.name == "mysql" and not getattr(dialect, "is_mariadb", False):
        # MySQL 8 的 NOWAIT 共享锁使用 FOR SHARE，不使用旧式 LOCK IN SHARE MODE。
        return statement.suffix_with("FOR SHARE NOWAIT", dialect="mysql")
    return statement.with_for_update(read=True, nowait=True)
