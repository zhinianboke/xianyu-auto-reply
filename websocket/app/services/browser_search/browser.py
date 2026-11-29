"""启动搜索专用 Chromium，并释放每次请求的浏览器和驱动。"""
from __future__ import annotations

import asyncio

from loguru import logger
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

from app.core.config import get_settings
from common.utils.async_cleanup import complete_before_cancellation
from common.utils.browser_utils import ensure_playwright_browser_path, get_chromium_executable_path
from common.utils.xianyu_utils import trans_cookies


def browser_error_message(exc: Exception) -> str:
    """将浏览器故障转换成搜索接口可展示的错误。"""
    message = str(exc)
    if "Executable doesn't exist" in message:
        return "WebSocket 服务的 Chromium 未安装"
    if isinstance(exc, PlaywrightTimeoutError):
        return "闲鱼页面加载或操作超时，请稍后重试"
    if "BrowserType.launch" in message:
        return "WebSocket 服务无法启动 Chromium"
    if isinstance(exc, PlaywrightError):
        return "闲鱼页面访问或操作失败，请稍后重试"
    return message or "闲鱼浏览器搜索失败"


class BrowserManager:
    """为单次搜索创建独立的临时浏览器上下文。"""

    SEARCH_INPUT_SELECTORS = (
        'input[class*="search-input"]', 'input[placeholder*="搜"]',
        'input#search-input', 'input[type="text"]',
    )
    NEXT_PAGE_SELECTORS = (
        '[class*="search-page-tiny-arrow-right"]', 'button[aria-label="下一页"]',
        'button:has-text("下一页")', 'a:has-text("下一页")', '.ant-pagination-next',
        'a[aria-label="下一页"]',
    )

    def __init__(self):
        self._driver_task = None
        self._playwright_context = None
        self.browser = None
        self.context = None
        self.page = None

    async def init_browser(self, headless: bool = True) -> None:
        """启动 Chromium 并打开本次搜索的页面。"""
        ensure_playwright_browser_path()
        self._playwright_context = async_playwright()
        self._driver_task = asyncio.create_task(self._playwright_context.start())
        driver = await asyncio.shield(self._driver_task)
        settings = get_settings()
        force_headless = "browser_headless" in settings.model_fields_set and settings.browser_headless
        launch_options = {
            "headless": headless or force_headless,
            "args": ["--disable-dev-shm-usage", "--lang=zh-CN"],
        }
        chromium_path = get_chromium_executable_path()
        if chromium_path:
            launch_options["executable_path"] = chromium_path
        self.browser = await driver.chromium.launch(**launch_options)
        self.context = await self.browser.new_context(
            locale="zh-CN",
            viewport={"width": 1280, "height": 720},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        self.page = await self.context.new_page()

    async def close_browser(self) -> None:
        """等待清理完成，即使上层在浏览器关闭中途取消请求。"""
        await complete_before_cancellation(self._close(), operation="关闭商品搜索浏览器")

    async def _close(self) -> None:
        """关闭上下文所属浏览器，独立尝试停止 Playwright 驱动。"""
        try:
            if self.browser is not None:
                await asyncio.wait_for(self.browser.close(), timeout=5)
        except Exception:
            logger.exception("关闭搜索浏览器失败")
        finally:
            try:
                if self._driver_task is not None:
                    try:
                        await asyncio.wait_for(self._driver_task, timeout=5)
                    except Exception:
                        logger.exception("搜索浏览器驱动未完成初始化")

                if self._playwright_context is not None:
                    await asyncio.wait_for(self._playwright_context.__aexit__(None, None, None), timeout=5)
            except Exception:
                logger.exception("停止搜索浏览器驱动失败")
            finally:
                self._driver_task = self._playwright_context = None
                self.browser = self.context = self.page = None

    async def set_cookies(self, cookie_value: str) -> None:
        """仅在本次上下文中写入闲鱼账号 Cookie。"""
        cookies = [
            {"name": name, "value": value, "domain": ".goofish.com", "path": "/"}
            for name, value in trans_cookies(cookie_value).items()
        ]
        if not cookies:
            raise ValueError("账号 Cookie 为空或格式错误，请先登录")
        await self.context.add_cookies(cookies)

    async def navigate_to(self, url: str, timeout: int = 30000) -> None:
        """导航到调用方指定的闲鱼页面。"""
        await self.page.goto(url, timeout=timeout, wait_until="domcontentloaded")

    async def fill_search_input(self, keyword: str) -> None:
        """等待任一可见搜索框并输入关键词。"""
        selector = ", ".join(f"{value}:visible" for value in self.SEARCH_INPUT_SELECTORS)
        try:
            await self.page.locator(selector).first.wait_for(timeout=5000)
            for value in self.SEARCH_INPUT_SELECTORS:
                search = self.page.locator(f"{value}:visible").first
                if await search.is_visible():
                    await search.fill(keyword, timeout=5000)
                    return
        except PlaywrightTimeoutError as exc:
            raise RuntimeError("未找到可用的闲鱼搜索框") from exc
        raise RuntimeError("未找到可用的闲鱼搜索框")

    async def click_next_page(self) -> bool:
        """等待可用的分页按钮，返回是否成功点击。"""
        disabled = ':is([disabled], [aria-disabled="true"], .ant-pagination-disabled, .disabled)'
        selector = ", ".join(
            f"{value}:visible:not({disabled}, {disabled} *)" for value in self.NEXT_PAGE_SELECTORS
        )
        try:
            await self.page.locator(selector).first.click(timeout=3000)
        except PlaywrightTimeoutError:
            return False
        return True
