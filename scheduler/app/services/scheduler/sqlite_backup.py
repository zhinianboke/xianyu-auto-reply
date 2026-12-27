"""在数据库运行期间安全生成 SQLite 压缩快照。"""
from __future__ import annotations

import gzip
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


def backup_sqlite(database: Path, destination: Path) -> tuple[int, int]:
    """备份完整 SQLite 数据库（含 WAL 已提交内容），返回实际表数与总行数。"""
    with TemporaryDirectory(prefix=".sqlite_backup_", dir=destination.parent) as tmp:
        snapshot = Path(tmp) / "snapshot.sqlite3"
        compressed = Path(tmp) / destination.name
        with (
            closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=15)) as source,
            closing(sqlite3.connect(snapshot)) as target,
        ):
            source.backup(target, pages=1024, sleep=0.1)
            tables = target.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
            ).fetchall()
            total_rows = 0
            for (table,) in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                total_rows += target.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
        with snapshot.open("rb") as src, gzip.open(compressed, "wb") as dest:
            shutil.copyfileobj(src, dest)
        compressed.replace(destination)
    return len(tables), total_rows
