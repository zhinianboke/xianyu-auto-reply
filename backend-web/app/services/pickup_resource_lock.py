"""Backend-Web 提货锁的公共实现入口。"""

from common.db.shared_row_lock import lock_exclusive_read as lock_pickup_write
from common.db.shared_row_lock import lock_shared_read as lock_pickup_read

__all__ = ["lock_pickup_read", "lock_pickup_write"]
