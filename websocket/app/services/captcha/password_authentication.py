"""使用临时浏览器完成已有账号认证，由 Backend-Web 处理认证结果。"""

from __future__ import annotations

import threading
from asyncio import TimerHandle
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from common.utils.password_login import password_login_failure_reason


@dataclass
class BrowserPasswordAuthentication:
    account_id: str
    owner_id: int
    cancelled: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] = field(default_factory=lambda: {"status": "processing"}, repr=False)
    expiry: TimerHandle | None = field(default=None, repr=False)

    def authenticate(self, account: str, password: str, show_browser: bool) -> None:
        from app.services.captcha.concurrency import should_skip_account
        from app.services.captcha.xianyu_slider_stealth import (
            BaxiaPunishCaptchaException,
            LoginPageErrorException,
            XianyuSliderStealth,
        )

        def on_verification(
            message: str,
            screenshot_path: str | None = None,
            verification_url: str | None = None,
        ) -> None:
            if not self.cancelled.is_set():
                self.result = {
                    "status": "verification_required",
                    "account_id": self.account_id,
                    "message": message,
                    "screenshot_path": screenshot_path,
                    "verification_url": verification_url,
                }

        slider = None
        try:
            if self.cancelled.is_set():
                return
            if should_skip_account(self.account_id):
                self.fail("账号已禁用，请先在账号管理中启用", "account_disabled")
                return

            slider = XianyuSliderStealth(user_id=self.account_id, headless=not show_browser)
            cookies = slider.login_with_password_playwright(
                account=account,
                password=password,
                show_browser=show_browser,
                notification_callback=on_verification,
                authentication_only=True,
                should_continue=lambda: not self.cancelled.is_set(),
            )
            if self.cancelled.is_set():
                return
            if cookies and cookies.get("unb"):
                self.result = {
                    "status": "authenticated",
                    "unb": cookies["unb"],
                    "cookies_str": "; ".join(f"{name}={value}" for name, value in cookies.items()),
                }
            elif self.result.get("status") == "verification_required":
                self.fail("人脸验证超时，请重新发起重登", "verification_timeout")
            else:
                self.fail("闲鱼登录未返回有效会话，请稍后重试")
        except BaxiaPunishCaptchaException:
            self.fail("闲鱼要求额外验证，请稍后重试或在闲鱼内处理", "verification_required")
        except LoginPageErrorException as exc:
            reason = password_login_failure_reason(str(exc))
            message = (
                "闲鱼账号或密码错误，请核对已保存的登录信息"
                if reason == "invalid_credentials"
                else "闲鱼拒绝登录，请检查闲鱼账号状态后重试"
            )
            self.fail(message, reason)
        except Exception as exc:
            logger.warning(f"【{self.account_id}】浏览器重登异常: {type(exc).__name__}")
            self.fail("浏览器登录服务异常，请稍后重试", "login_unavailable")
        finally:
            if slider is not None:
                slider.close()

    def fail(self, message: str, reason: str = "authentication_failed") -> None:
        if not self.cancelled.is_set():
            self.result = {"status": "failed", "error": message, "failure_reason": reason}
