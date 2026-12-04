"""密码登录建号时，user_id 必须真正传到 CookieManager 的 user_id 形参。

CookieManager.add_cookie 的第 3 个位置参数是 kw_list，不是 user_id。
一旦按位置传错，账号实例会以 user_id=None 启动，随后：
- 自动发货取卡抛「缺少发货所属用户，无法验证卡券权限」
- 后台手动发货被「订单与卖家账号归属不一致」拦下

修复后 kw_list/user_id 改为仅限关键字参数，位置误传会直接 TypeError。

运行（websocket 目录下）：
    python -m unittest tests.test_password_login_cookie_args -v
"""

from __future__ import annotations

import asyncio
import inspect
import pathlib
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.services.xianyu.cookie_manager import CookieManager  # noqa: E402


def _bare_manager() -> CookieManager:
    manager = object.__new__(CookieManager)
    manager.keywords = {}
    manager.cookie_status = {}
    manager.auto_confirm_settings = {}
    manager._mark_account_change = lambda _cookie_id: None
    manager._run_in_loop = lambda coro: asyncio.run(coro)
    return manager


class PasswordLoginCookieArgsTest(unittest.TestCase):
    def test_keyword_user_id_reaches_add_cookie_async(self) -> None:
        manager = _bare_manager()
        with patch.object(CookieManager, "_add_cookie_async", new=AsyncMock()) as add_cookie_async:
            manager.add_cookie("account-1", "cookie-value", user_id=7)

        args = add_cookie_async.await_args.args
        self.assertEqual("account-1", args[0])
        self.assertEqual("cookie-value", args[1])
        self.assertEqual(7, args[2], "user_id 必须作为第三个位置参数传给 _add_cookie_async")

    def test_user_id_is_keyword_only(self) -> None:
        params = inspect.signature(CookieManager.add_cookie).parameters
        self.assertIn("user_id", params)
        self.assertIs(
            params["user_id"].kind,
            inspect.Parameter.KEYWORD_ONLY,
            "user_id 应为仅限关键字参数，避免再次被位置传参错位",
        )

    def test_positional_user_id_is_rejected(self) -> None:
        manager = _bare_manager()
        with self.assertRaises(TypeError):
            manager.add_cookie("account-1", "cookie-value", 7)


if __name__ == "__main__":
    unittest.main()