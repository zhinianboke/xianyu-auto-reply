"""api 卡券请求配置的解析与请求形态。

前端卡券表单把 api_config 的 headers/params 以 JSON 字符串落库，websocket 发货
路径会先 json.loads 并把 params 当 POST body；backend-web 的手动发货路径漏了
同样的处理，字符串直接交给 httpx 会 ValueError，异常被吞后静默返回 None。

运行（backend-web 目录下）：
    python -m unittest tests.test_card_api_config -v
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.services.card_delivery_service import CardDeliveryMixin  # noqa: E402


class _FakeResponse:
    status_code = 200
    text = json.dumps({"data": {"card_key": "KAMI-TEST-0001"}})

    def raise_for_status(self) -> None:
        return None


class _FakeClient:
    """记录调用参数，替代 httpx.AsyncClient。"""

    calls: list[tuple[str, dict]] = []

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def get(self, url, **kwargs):
        _FakeClient.calls.append(("GET", {"url": url, **kwargs}))
        return _FakeResponse()

    async def post(self, url, **kwargs):
        _FakeClient.calls.append(("POST", {"url": url, **kwargs}))
        return _FakeResponse()


class _StubDelivery(CardDeliveryMixin):
    def __init__(self, api_config: dict) -> None:
        self.session = None
        self._api_config = api_config

    async def _card(self):
        return mock.Mock(
            id=1,
            enabled=True,
            type="api",
            api_config=json.dumps(self._api_config),
        )


def _run_case(delivery: _StubDelivery, api_config: dict) -> tuple[str | None, list]:
    _FakeClient.calls = []

    async def _go():
        card = await delivery._card()
        return await delivery._call_card_api(card)

    with mock.patch("app.services.card_delivery_service.httpx.AsyncClient", _FakeClient):
        content = asyncio.run(_go())
    return content, _FakeClient.calls


class ApiCardConfigTest(unittest.TestCase):
    def test_json_string_headers_are_sent_as_dict(self) -> None:
        cfg = {
            "url": "http://example.test/api/card",
            "method": "POST",
            "timeout": 5,
            "headers": json.dumps({"X-Relay-Key": "k-1", "Content-Type": "application/json"}),
            "params": json.dumps({"denom": "10"}),
            "response_field": "data.card_key",
        }
        content, calls = _run_case(_StubDelivery(cfg), cfg)

        self.assertEqual("KAMI-TEST-0001", content)
        self.assertEqual(1, len(calls))
        method, kwargs = calls[0]
        self.assertEqual("POST", method)
        self.assertIsInstance(kwargs["headers"], dict, "headers 必须是 dict，不能把 JSON 字符串直接交给 httpx")
        self.assertEqual("k-1", kwargs["headers"]["X-Relay-Key"])

    def test_post_params_become_json_body(self) -> None:
        cfg = {
            "url": "http://example.test/api/card",
            "method": "POST",
            "timeout": 5,
            "headers": json.dumps({"Content-Type": "application/json"}),
            "params": json.dumps({"value": 10, "count": 1}),
            "response_field": "data.card_key",
        }
        _content, calls = _run_case(_StubDelivery(cfg), cfg)
        _method, kwargs = calls[0]

        self.assertEqual({"value": 10, "count": 1}, kwargs["json"], "POST 时 params 要作为 JSON body")
        self.assertNotIn("params", kwargs, "POST 不再把参数塞进 query")

    def test_post_defaults_content_type_to_json(self) -> None:
        cfg = {
            "url": "http://example.test/api/card",
            "method": "POST",
            "headers": json.dumps({"X-Relay-Key": "k-1"}),
            "params": json.dumps({"denom": "10"}),
            "response_field": "data.card_key",
        }
        _content, calls = _run_case(_StubDelivery(cfg), cfg)
        _method, kwargs = calls[0]

        lowered = {k.lower(): v for k, v in kwargs["headers"].items()}
        self.assertEqual("application/json", lowered.get("content-type"))

    def test_get_keeps_params_as_query(self) -> None:
        cfg = {
            "url": "http://example.test/api/card",
            "method": "GET",
            "headers": "{}",
            "params": json.dumps({"denom": "10"}),
            "response_field": "data.card_key",
        }
        _content, calls = _run_case(_StubDelivery(cfg), cfg)
        method, kwargs = calls[0]

        self.assertEqual("GET", method)
        self.assertEqual({"denom": "10"}, kwargs["params"])

    def test_empty_config_values_do_not_crash(self) -> None:
        cfg = {"url": "http://example.test/api/card", "method": "POST"}
        content, calls = _run_case(_StubDelivery(cfg), cfg)

        self.assertIsNotNone(content)
        _method, kwargs = calls[0]
        self.assertEqual("application/json", {k.lower(): v for k, v in kwargs["headers"].items()}.get("content-type"))
        self.assertEqual({}, kwargs["json"])


if __name__ == "__main__":
    unittest.main()