"""统一 Playwright 滑块页面的 Chrome UA 和 Client Hints。"""
from __future__ import annotations

from typing import Any


SLIDER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36"
)


def configure_slider_user_agent(context: Any, page: Any) -> None:
    """
    配置与 token 请求一致的 Chrome 139 Windows 指纹。

    Args:
        context: Playwright 浏览器上下文。
        page: 当前滑块页面。
    Returns:
        None
    """
    session = context.new_cdp_session(page)
    session.send(
        "Emulation.setUserAgentOverride",
        {
            "userAgent": SLIDER_USER_AGENT,
            "acceptLanguage": "zh-CN,zh;q=0.9,en;q=0.8",
            "platform": "Win32",
            "userAgentMetadata": {
                "brands": [
                    {"brand": "Not;A=Brand", "version": "99"},
                    {"brand": "Google Chrome", "version": "139"},
                    {"brand": "Chromium", "version": "139"},
                ],
                "fullVersionList": [
                    {"brand": "Not;A=Brand", "version": "99.0.0.0"},
                    {"brand": "Google Chrome", "version": "139.0.0.0"},
                    {"brand": "Chromium", "version": "139.0.0.0"},
                ],
                "fullVersion": "139.0.0.0",
                "platform": "Windows",
                "platformVersion": "10.0.0",
                "architecture": "x86",
                "model": "",
                "mobile": False,
                "bitness": "64",
                "wow64": False,
            },
        },
    )
