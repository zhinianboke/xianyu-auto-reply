"""数据库行锁：以当前记录校验授权及锁定资源，并兼容不同数据库版本。"""

from typing import ClassVar

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql import Select, roles
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.elements import ClauseElement
from sqlalchemy.sql.visitors import InternalTraversal


class _MySQLSharedLock(ClauseElement, roles.StatementOptionRole):
    """不含业务参数的共享锁后缀，在数据库连接识别版本后才生成 SQL。"""

    inherit_cache = True
    _traverse_internals: ClassVar[list[tuple[str, InternalTraversal]]] = []


class _MySQLExclusiveLock(_MySQLSharedLock):
    """独占行锁后缀，与共享锁共用服务器版本识别逻辑。"""

    inherit_cache = True


@compiles(_MySQLSharedLock)
@compiles(_MySQLExclusiveLock)
def _compile_mysql_row_lock(
    _clause: _MySQLSharedLock, compiler: SQLCompiler, **_kwargs
) -> str:
    """按实际版本生成行锁；旧版和未知版本保留行锁并使用默认锁等待。"""
    dialect = compiler.dialect
    version = dialect.server_version_info or ()
    is_shared = not isinstance(_clause, _MySQLExclusiveLock)
    nowait = False
    if dialect.name == "mariadb" or getattr(dialect, "is_mariadb", False):
        # MariaDB 可能在实际版本前附加 MySQL 的 5.5.5 协议兼容前缀。
        if version[:3] == (5, 5, 5):
            version = version[3:]
        nowait = version >= (10, 3)
    elif version >= (8, 0, 1):
        nowait = True
        if is_shared:
            return "FOR SHARE NOWAIT"
    clause = "LOCK IN SHARE MODE" if is_shared else "FOR UPDATE"
    return f"{clause} NOWAIT" if nowait else clause


def lock_shared_read(statement: Select, session: AsyncSession) -> Select:
    """为指定会话的查询添加共享行锁，支持 NOWAIT 的版本保留立即失败行为。"""
    dialect = session.get_bind().dialect
    if dialect.name in {"mysql", "mariadb"}:
        return statement.suffix_with(_MySQLSharedLock(), dialect=dialect.name)
    return statement.with_for_update(read=True, nowait=True)


def lock_exclusive_read(statement: Select, session: AsyncSession, *, nowait: bool = True) -> Select:
    """为查询添加独占行锁；可选择等待，或在支持的数据库上立即返回锁冲突。"""
    if not nowait:
        return statement.with_for_update()
    dialect = session.get_bind().dialect
    if dialect.name in {"mysql", "mariadb"}:
        return statement.suffix_with(_MySQLExclusiveLock(), dialect=dialect.name)
    return statement.with_for_update(nowait=True)
