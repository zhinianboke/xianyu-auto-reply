"""
数据库异常对外提示转换。

功能：
1. 识别数据库异常及已经转换为字符串的驱动错误
2. 对外仅返回中文提示，不包含 SQL、表字段、连接地址或驱动细节
"""
from __future__ import annotations

import re

from sqlalchemy.exc import DBAPIError, DisconnectionError, StatementError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

DATABASE_UNAVAILABLE_MESSAGE = "服务暂时不可用，请稍后重试"
DATABASE_OPERATION_ERROR_MESSAGE = "数据操作失败，请稍后重试"
DATABASE_LOCK_WAIT_TIMEOUT_MESSAGE = "数据库锁等待超时，请稍后重试"
DATABASE_DEADLOCK_MESSAGE = "数据库事务发生死锁，请稍后重试"

_DATABASE_DETAIL = re.compile(
    r"\bsqlalchemy\.exc\.|\b(?:pymysql|asyncmy|aiomysql|MySQLdb|sqlite3|"
    r"mysql\.connector|psycopg2?|asyncpg)\.(?:err\.|errors\.|exceptions\.)?"
    r"\w*(?:Error|Exception)\b|\[SQL\s*:|\[parameters\s*:|sqlalche\.me/e/|"
    r"\bSQLSTATE\b|\bUnknown column\b|\bUnknown database\b|"
    r"\bTable ['\"`][^\n]+?doesn't exist|\bno such (?:table|column):|"
    r"\b(?:UNIQUE|NOT NULL|FOREIGN KEY|CHECK) constraint failed|"
    r"\bnear [^\n]+?syntax error|\bsyntax error at or near\b|"
    r"\b(?:column|relation) [^\n]+?does not exist|"
    r"\bYou have an error in your SQL syntax|\bDuplicate entry [^\n]+?for key\b|"
    r"\bData too long for column\b|\bColumn [^\n]+?cannot be null|"
    r"\b(?:Field [^\n]+?doesn't have a default value|Data truncated for column|Unknown table)|"
    r"\bColumn count doesn't match value count|\bCommands out of sync|"
    r"\bOut of range value for column|"
    r"\bIncorrect (?:integer|decimal|datetime|string) value|"
    r"\b(?:SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|EXECUTE) command denied to user|"
    r"\b(?:Cannot add or update|Cannot delete or update) a (?:child|parent) row|"
    r"\b(?:Lock wait timeout exceeded|Deadlock found when trying to get lock)|"
    r"\b(?:DBAPIError|DatabaseError|OperationalError|ProgrammingError|IntegrityError|"
    r"DataError|StatementError|PendingRollbackError|DisconnectionError)\b|"
    r"\bQueuePool limit\b",
    re.IGNORECASE,
)
_DATABASE_CONNECTION_DETAIL = re.compile(
    r"(?:can(?:not|'t)|could not|unable to) connect to (?:MySQL|MariaDB|database)|"
    r"Access denied for user|Unknown database|Too many connections|"
    r"Unknown (?:MySQL|MariaDB) server host|"
    r"(?:Lost connection to|server has gone away).*?(?:MySQL|MariaDB)|"
    r"(?:MySQL|MariaDB) server has gone away|is blocked because of many connection errors|"
    r"Host [^\n]+? is not allowed to connect to this (?:MySQL|MariaDB) server|"
    r"数据库连接(?:失败|异常|超时)|连接数据库(?:失败|异常|超时)|"
    r"(?:MySQL|MariaDB|PostgreSQL).*?(?:connection refused|connection reset|timed? out)|"
    r"QueuePool limit|unable to open database file",
    re.IGNORECASE,
)
_DATABASE_DIAGNOSTIC = re.compile(
    r"\b(?:mysql|mariadb|postgresql|postgres|sqlite)(?:\+[a-z0-9_]+)?://|"
    r"数据库(?:查询|操作|执行|请求)(?:失败|异常|错误)",
    re.IGNORECASE,
)
_CONNECTION_DETAIL = re.compile(
    r"connection refused|connection reset|connection (?:is )?closed|"
    r"timed? out|timeout|10061|10060|11001|name or service not known",
    re.IGNORECASE,
)
_CONNECTION_CODES = {1040, 1042, 1043, 1044, 1045, 1049, 1129, 1130, 1203,
                     2002, 2003, 2005, 2006, 2013, 2026, 2055}
_DRIVER_MODULES = ("sqlalchemy.exc", "pymysql", "asyncmy", "aiomysql", "MySQLdb",
                   "mysql.connector", "sqlite3", "psycopg", "asyncpg")
_MYSQL_ERROR_TUPLE = re.compile(r"\(\s*([1-4]\d{3})\s*,\s*['\"]")
_MYSQL_CONNECTION_REASON = re.compile(
    r"(?:can(?:not|'t)|could not|unable to) connect to (?:[\w-]+ )?server|"
    r"SSL connection error|connection refused|connection reset|timed? out|10061|10060|11001",
    re.IGNORECASE,
)


def _database_exception_chain(exc: BaseException) -> list[BaseException]:
    """展开包装异常、驱动原始异常和异常组；参数为异常，返回去重后的异常列表。"""
    pending = [exc]
    result = []
    visited = set()
    while pending:
        current = pending.pop()
        if id(current) in visited:
            continue
        visited.add(id(current))
        result.append(current)
        related = [current.__cause__, current.__context__, getattr(current, "orig", None)]
        related.extend(getattr(current, "exceptions", ()))
        pending.extend(item for item in related if isinstance(item, BaseException))
    return result


def get_public_database_error_message(exc: BaseException | str) -> str | None:
    """
    将已知数据库异常转换为可展示的中文提示。

    Args:
        exc: 原始异常，或者接口/历史记录中的异常字符串

    Returns:
        数据库异常对应的中文提示；非数据库错误返回 None，不改写业务校验原因
    """
    errors = _database_exception_chain(exc) if isinstance(exc, BaseException) else [exc]
    database_error = False
    for error in errors:
        # ORM 异常的字符串还包含 SQL 与绑定参数，分类只读取驱动原始原因。
        original = getattr(error, "orig", None)
        text = str(original if isinstance(original, BaseException) else error)
        driver_error = isinstance(error, BaseException) and any(
            cls.__module__.startswith(_DRIVER_MODULES) for cls in type(error).__mro__
        )
        original_args = getattr(original, "args", ())
        error_code = original_args[0] if original_args and isinstance(original_args[0], int) else None
        if error_code == 1205 or re.search(r"\bLock wait timeout exceeded\b", text, re.IGNORECASE):
            return DATABASE_LOCK_WAIT_TIMEOUT_MESSAGE
        if error_code == 1213 or re.search(r"\bDeadlock found when trying to get lock\b", text, re.IGNORECASE):
            return DATABASE_DEADLOCK_MESSAGE
        if isinstance(error, (SQLAlchemyTimeoutError, DisconnectionError)) or (
            isinstance(error, DBAPIError) and error.connection_invalidated
        ):
            return DATABASE_UNAVAILABLE_MESSAGE
        if driver_error and error.args and isinstance(error.args[0], int):
            if error.args[0] in _CONNECTION_CODES:
                return DATABASE_UNAVAILABLE_MESSAGE
            database_error = True
            continue
        mysql_error = _MYSQL_ERROR_TUPLE.search(text)
        if _DATABASE_CONNECTION_DETAIL.search(text):
            return DATABASE_UNAVAILABLE_MESSAGE
        if (mysql_error and int(mysql_error.group(1)) in _CONNECTION_CODES
                and (_MYSQL_CONNECTION_REASON.search(text)
                     or (int(mysql_error.group(1)) == 2002 and "No such file or directory" in text))):
            return DATABASE_UNAVAILABLE_MESSAGE
        if driver_error and _CONNECTION_DETAIL.search(text) and not _DATABASE_DETAIL.search(text):
            return DATABASE_UNAVAILABLE_MESSAGE
        database_error = (database_error or driver_error or isinstance(error, StatementError)
                          or bool(_DATABASE_DETAIL.search(text))
                          or bool(_DATABASE_DIAGNOSTIC.search(text)))
    return DATABASE_OPERATION_ERROR_MESSAGE if database_error else None


__all__ = ["DATABASE_DEADLOCK_MESSAGE", "DATABASE_LOCK_WAIT_TIMEOUT_MESSAGE",
           "DATABASE_OPERATION_ERROR_MESSAGE", "DATABASE_UNAVAILABLE_MESSAGE",
           "get_public_database_error_message"]
