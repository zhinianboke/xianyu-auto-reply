"""按提货订单保存的上级链核对资金差额，不递归推测历史用户关系。"""
from __future__ import annotations


def mismatched_upstreams(user: dict, users: dict, relationships: dict) -> list[dict]:
    """返回余额非零提货发起人的异常上级/上上级，任意一层不一致即命中。

    Args:
        user: 已核对资金的提货发起人。
        users: 同一 SQL 快照的全用户资金汇总。
        relationships: 提货订单去重的发起人到上级/上上级关系。
    Returns:
        按层级和用户编号排序的异常上级资金汇总；同层同用户只返回一次。
    Raises:
        ValueError: 有效目标的订单指向不存在的上级用户，禁止用虚构零余额判定。
    """
    if user["actual"] == 0:
        return []
    matched = {}
    for upstream_id, grandparent_id in relationships.get(user["id"], ()):
        for level, ancestor_id in ((1, upstream_id), (2, grandparent_id)):
            # 自关联不是上级；同一订单的货主与直接上级相同时只核对一次。
            if ancestor_id is None or ancestor_id == user["id"] or (level == 2 and ancestor_id == upstream_id):
                continue
            ancestor = users.get(ancestor_id)
            if ancestor is None:
                raise ValueError(f"用户「{user['username']}」的提货订单关联上级用户不存在，本次检查未完成")
            # 上级真实余额为零但流水净额非零仍然是不一致，与发起人的非零条件分开。
            if ancestor["difference"] != 0:
                matched[level, ancestor_id] = {"level": level, "user": ancestor}
    return [matched[key] for key in sorted(matched)]
