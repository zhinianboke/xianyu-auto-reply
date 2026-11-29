"""提取数据罗盘商品详情并补充列表字段。"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from loguru import logger

from app.services.browser_search.browser import BrowserManager
from app.services.browser_search.slider_handler import SliderHandler
from common.services.xianyu_detail_client import DETAIL_API
from common.services.xianyu_direct_payload import extract_item_id_from_url
from common.utils.async_cleanup import complete_before_cancellation
from common.utils.xianyu_utils import canonical_goofish_item_url


@dataclass(frozen=True)
class GoofishCompassConfig:
    headless: bool = True
    detail_concurrency: int = 3
    navigation_timeout_ms: int = 30000
    detail_response_timeout_ms: int = 7000


def deep_find_first(obj: Any, keys: set[str]) -> Any:
    """查找第三方响应中首个带指定键的非空值。"""
    stack: list[Any] = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k in keys and v not in (None, "", [], {}):
                    return v
                stack.append(v)
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


class CompassDetailFetcher:
    """从商品详情响应和页面读取商品字段。"""

    MTOP_API_URL_HINTS = ("/h5/mtop.", "/h5/mtop", "mtop.")

    DETAIL_API_URL_HINTS = (
        DETAIL_API,
        "mtop.taobao.idle.detail",
        "mtop.taobao.idle.item.detail",
        "mtop.taobao.idle.item.pc.detail",
        "mtop.taobao.idlemtopdetail",
        "idlemtopdetail",
        "idle.detail",
        "detail",
        "item.detail",
    )

    def __init__(self, browser: BrowserManager, config: GoofishCompassConfig, slider_handler: SliderHandler):
        self.browser = browser
        self.config = config
        self.slider_handler = slider_handler

    @classmethod
    def _is_mtop_api_url(cls, url: str) -> bool:
        u = url or ""
        return any(h in u for h in cls.MTOP_API_URL_HINTS)

    @classmethod
    def _is_detail_api_url(cls, url: str) -> bool:
        u = url or ""
        if not cls._is_mtop_api_url(u):
            return False
        return any(hint in u for hint in cls.DETAIL_API_URL_HINTS)

    @staticmethod
    def _normalize_item_url(*, item: dict[str, Any]) -> str:
        """将现有商品标识解析为闲鱼详情地址。"""
        raw_url = str(item.get("item_url") or "").strip()
        item_id = str(item.get("item_id") or "").strip() or extract_item_id_from_url(raw_url)

        if item_id:
            return canonical_goofish_item_url(item_id)
        parsed = urlparse(raw_url)
        if parsed.scheme == "https" and parsed.netloc.lower() in {"www.goofish.com", "goofish.com"}:
            return raw_url
        return ""

    @staticmethod
    def _parse_cn_number(value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        if not isinstance(value, str):
            return None
        s = value.strip()
        if not s:
            return None
        s = s.replace(",", "")
        m = re.match(r"^(\d+(?:\.\d+)?)(?:\s*)(万|w|W)?$", s)
        if not m:
            digits = re.findall(r"\d+(?:\.\d+)?", s)
            if not digits:
                return None
            num = float(digits[0])
            if ("万" in s) or ("w" in s.lower()):
                num *= 10000
            return int(num)
        num = float(m.group(1))
        if (m.group(2) or "") in ("万", "w", "W"):
            num *= 10000
        return int(num)

    @staticmethod
    def _normalize_price_text(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return f"¥{value:g}"
        if isinstance(value, str):
            s = re.sub(r"\s+", "", value)
            if not s:
                return None
            if s.startswith(("¥", "￥")):
                s = "¥" + s.lstrip("¥￥")
            elif re.match(r"^\d+(?:\.\d+)?$", s):
                s = f"¥{s}"
            return s
        if isinstance(value, list):
            parts: list[str] = []
            for v in value:
                if isinstance(v, dict) and "text" in v:
                    t = str(v.get("text") or "")
                    if t:
                        parts.append(t)
                elif isinstance(v, str):
                    parts.append(v)
            return CompassDetailFetcher._normalize_price_text("".join(parts))
        if isinstance(value, dict):
            for k in ("text", "priceText", "price_text", "value", "amount", "price", "currentPrice"):
                if k in value and value.get(k) not in (None, "", [], {}):
                    return CompassDetailFetcher._normalize_price_text(value.get(k))
        return None

    @classmethod
    def _extract_detail_from_payloads(cls, payloads: list[dict[str, Any]]) -> dict[str, Any]:
        """合并详情请求返回的字段，后续响应仅覆盖其实际提供的字段。"""
        fields: dict[str, Any] = {}
        for payload in payloads:
            fields.update(cls._extract_detail_fields(payload["data"]))
        return fields

    @classmethod
    def _extract_detail_fields(cls, data: dict[str, Any]) -> dict[str, Any]:
        """解析单个详情响应中的描述、价格和计数。"""
        description = deep_find_first(
            data,
            {
                "desc",
                "description",
                "itemDesc",
                "item_desc",
                "detail",
                "content",
                "text",
            },
        )
        if isinstance(description, dict):
            description = None
        if isinstance(description, list):
            description = None

        price_value = deep_find_first(
            data,
            {
                "price",
                "currentPrice",
                "current_price",
                "sellPrice",
                "sell_price",
                "itemPrice",
                "item_price",
                "auctionPrice",
                "auction_price",
                "priceText",
                "price_text",
                "rawPrice",
                "raw_price",
            },
        )

        view_value = deep_find_first(
            data,
            {
                "viewCount",
                "view_count",
                "browseCount",
                "browse_count",
                "pv",
                "pageView",
                "page_view",
                "readCount",
            },
        )
        want_value = deep_find_first(
            data,
            {"wantCount", "want_count", "wantNum", "want_num", "likeCount", "like_count"},
        )

        view_count = cls._parse_cn_number(view_value)
        want_count = cls._parse_cn_number(want_value)
        price_text = cls._normalize_price_text(price_value)

        result: dict[str, Any] = {}
        if isinstance(description, str):
            desc_clean = re.sub(r"\s+", " ", description).strip()
            if desc_clean:
                result["description"] = desc_clean
        if price_text:
            result["price"] = price_text
        if view_count is not None:
            result["view_count"] = view_count
        if want_count is not None:
            result["want_count"] = want_count
        return result

    async def _extract_detail_from_dom(self, page: Any) -> dict[str, Any]:
        """读取页面中当前存在的字段，缺失元素直接跳过。"""
        snapshot = await page.evaluate("""
            () => ({
                scripts: Array.from(document.querySelectorAll('script[type="application/ld+json"]'))
                    .slice(0, 6).map(script => script.textContent),
                description: document.querySelector('meta[name="description"]')?.content,
                body: document.body?.innerText.slice(0, 20000) ?? "",
            })
        """)
        result: dict[str, Any] = {}

        for raw in snapshot["scripts"]:
            if not raw or not raw.strip():
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                logger.info("闲鱼商品页面包含无法解析的结构化数据")
                continue

            for obj in data if isinstance(data, list) else [data]:
                if not isinstance(obj, dict):
                    continue
                if isinstance(obj.get("description"), str):
                    description = re.sub(r"\s+", " ", obj["description"]).strip()
                    if description:
                        result.setdefault("description", description[:5000])
                offers = obj.get("offers")
                if isinstance(offers, dict):
                    price = next(
                        (offers[key] for key in ("price", "lowPrice", "highPrice") if offers.get(key) not in (None, "")),
                        None,
                    )
                    price_text = self._normalize_price_text(price)
                    if price_text:
                        result.setdefault("price", price_text)

        meta_description = re.sub(r"\s+", " ", snapshot["description"] or "").strip()
        if meta_description:
            result.setdefault("description", meta_description[:5000])

        body = re.sub(r"\s+", " ", snapshot["body"])
        if "price" not in result:
            price_match = re.search(r"(?:售价|价格|卖价|现价)[:：]?\s*([¥￥]?\s*\d+(?:\.\d+)?)", body)
            price_match = price_match or re.search(r"([¥￥]\s*\d+(?:\.\d+)?)", body)
            if price_match:
                result["price"] = self._normalize_price_text(price_match.group(1))
        want = re.search(r"(\d+(?:\.\d+)?\s*万?)\s*人想要", body)
        if want:
            result["want_count"] = self._parse_cn_number(want.group(1))
        view = re.search(r"(?:浏览量|浏览)[:：]?\s*(\d+(?:\.\d+)?\s*万?)", body)
        view = view or re.search(r"(\d+(?:\.\d+)?\s*万?)\s*(?:浏览量|浏览)", body)
        if view:
            result["view_count"] = self._parse_cn_number(view.group(1))

        return result

    async def fetch(self, item: dict[str, Any]) -> dict[str, Any]:
        """读取单个商品的详情字段并在结束时关闭详情页。"""
        if not self.browser.context:
            return {}

        item_url = self._normalize_item_url(item=item)
        if not item_url:
            return {}

        detail_payloads: list[dict[str, Any]] = []
        detail_received = asyncio.Event()
        response_tasks: set[asyncio.Task] = set()
        error: str | None = None

        page = await self.browser.context.new_page()

        async def read_response(resp: Any) -> None:
            """读取本次详情响应，保留已提供字段和真实失败原因。"""
            nonlocal error
            try:
                if getattr(resp, "status", 0) != 200:
                    error = f"闲鱼商品详情请求失败（HTTP {resp.status}）"
                    return
                payload = await resp.json()
                if isinstance(payload, dict):
                    statuses = payload.get("ret")
                    failures = [
                        str(status) for status in statuses
                        if status and not str(status).startswith("SUCCESS")
                    ] if isinstance(statuses, list) else []
                    if failures:
                        error = "；".join(failures)
                        return
                    data = payload.get("data")
                    if isinstance(data, dict) and data:
                        detail_payloads.append(payload)
                        detail_received.set()
            except Exception:
                logger.exception("读取商品详情响应失败")

        def on_response(resp: Any) -> None:
            """登记响应读取任务，供详情页结束时取消并等待收尾。"""
            if not self._is_detail_api_url(getattr(resp, "url", "")):
                return
            task = asyncio.create_task(read_response(resp))
            response_tasks.add(task)
            task.add_done_callback(response_tasks.discard)

        page.on("response", on_response)

        async def wait_for_detail(timeout_ms: int) -> None:
            """等待响应监听器捕获详情，超时则继续读取页面。"""
            try:
                await asyncio.wait_for(detail_received.wait(), timeout_ms / 1000)
            except TimeoutError:
                logger.info("等待商品详情接口响应结束，继续读取页面")

        try:
            await page.goto(item_url, timeout=self.config.navigation_timeout_ms, wait_until="domcontentloaded")
            await wait_for_detail(min(2500, self.config.detail_response_timeout_ms))

            captcha_ok = await self.slider_handler.handle_verification(
                page=page,
                max_retries=3,
            )
            if not captcha_ok:
                return {"detail_error": "闲鱼商品详情需要验证，请确认账号登录状态后重试"}

            # 验证成功后页面可能重新请求详情，保留此前字段并完整等待新响应。
            deadline = asyncio.get_running_loop().time() + self.config.detail_response_timeout_ms / 1000
            detail = self._extract_detail_from_payloads(detail_payloads)
            required_fields = {"description", "price", "view_count", "want_count"}
            while not required_fields.issubset(detail):
                # 到达总等待时间后保留已读取的字段，由 DOM 补充缺失值。
                remaining_ms = int((deadline - asyncio.get_running_loop().time()) * 1000)
                if remaining_ms <= 0:
                    break
                detail_received.clear()
                await wait_for_detail(remaining_ms)
                detail = self._extract_detail_from_payloads(detail_payloads)

            dom_detail: dict[str, Any] = {}
            if (
                not detail
                or detail.get("description") in (None, "")
                or detail.get("price") in (None, "")
                or detail.get("view_count") is None
                or detail.get("want_count") is None
            ):
                try:
                    dom_detail = await asyncio.wait_for(self._extract_detail_from_dom(page), timeout=2)
                except Exception as exc:
                    logger.warning("读取闲鱼商品详情页字段失败: {}", exc)

            if dom_detail:
                merged = dict(detail or {})
                for k, v in dom_detail.items():
                    if v in (None, "", [], {}):
                        continue
                    if merged.get(k) in (None, "", [], {}):
                        merged[k] = v
                detail = merged

            if error and not required_fields.issubset(detail):
                detail["detail_error"] = error[:255]
            if detail:
                return detail

            return {"detail_error": "未读取到闲鱼商品详情"}
        finally:
            async def close_page() -> None:
                """移除响应监听，等待读取任务退出并关闭详情页。"""
                page.remove_listener("response", on_response)
                tasks = tuple(response_tasks)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                try:
                    await asyncio.wait_for(page.close(), timeout=3)
                except Exception as exc:
                    logger.warning("等待或关闭商品详情页时出错: {}", exc)

            await complete_before_cancellation(close_page(), operation="关闭商品详情页和响应读取任务")
