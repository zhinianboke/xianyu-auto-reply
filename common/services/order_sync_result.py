"""订单同步的累计计数、分页进度与最终结果。"""
from __future__ import annotations

from dataclasses import dataclass, field

INACTIVE_ORDER_SYNC_STATUSES = frozenset({"inactive", "disabled", "suspended", "deleted"})


@dataclass(frozen=True, slots=True)
class OrderSyncAccount:
    """同步所需账号字段的快照，不依赖数据库会话中的 ORM 状态。"""

    account_id: str
    owner_id: int
    cookie: str = field(repr=False)


@dataclass(slots=True)
class OrderSyncResult:
    """一次账号同步的进度；每次成功处理订单后更新，异常时保留已完成数量。"""

    total_fetched: int = 0
    new_inserted: int = 0
    updated: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)
    pages_completed: int = 0
    total_pages: int = 0

    def as_dict(self) -> dict:
        """返回当前进度快照，不与后续修改共享错误列表。"""
        return {
            "total_fetched": self.total_fetched,
            "new_inserted": self.new_inserted,
            "updated": self.updated,
            "failed": self.failed,
            "errors": self.errors.copy(),
            "pages_completed": self.pages_completed,
            "total_pages": self.total_pages,
        }


def order_sync_outcome(result: dict, *, completed_accounts: int = 0) -> tuple[str, str]:
    """按订单计数、错误及已完成账号数区分结果，生成中文提示。"""
    fetched = result["total_fetched"]
    counts = f"已处理 {fetched} 条，新增 {result['new_inserted']} 条，更新 {result['updated']} 条"
    errors = result["errors"]
    failed = result["failed"]
    if not errors and not failed:
        return "completed", f"订单同步完成：{counts}"
    outcome, title = (
        ("partial", "订单同步未全部完成") if fetched or completed_accounts
        else ("failed", "订单同步失败")
    )
    reasons = list(errors[:2])
    if failed:
        reasons.append(f"{failed} 条订单处理失败")
    return outcome, f"{title}：{counts}。{'；'.join(reasons)}"
