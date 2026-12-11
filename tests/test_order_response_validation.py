import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

try:
    import aiohttp  # noqa: F401
except ModuleNotFoundError:
    aiohttp_stub = types.ModuleType("aiohttp")
    aiohttp_stub.ClientError = OSError
    sys.modules["aiohttp"] = aiohttp_stub

try:
    import dotenv  # noqa: F401
except ModuleNotFoundError:
    dotenv_stub = types.ModuleType("dotenv")
    dotenv_stub.load_dotenv = lambda *a, **kw: False
    sys.modules["dotenv"] = dotenv_stub

try:
    import websocket._exceptions  # noqa: F401
except ModuleNotFoundError:
    ws_pkg = types.ModuleType("websocket")
    ws_exc = types.ModuleType("websocket._exceptions")
    ws_exc.WebSocketConnectionClosedException = ConnectionError
    sys.modules["websocket"] = ws_pkg
    sys.modules["websocket._exceptions"] = ws_exc

try:
    import eth_account  # noqa: F401
except ModuleNotFoundError:
    eth_stub = types.ModuleType("eth_account")
    eth_stub.Account = MagicMock()
    sys.modules["eth_account"] = eth_stub

try:
    import hyperliquid.exchange  # noqa: F401
except ModuleNotFoundError:
    hl_pkg = types.ModuleType("hyperliquid")
    hl_info = types.ModuleType("hyperliquid.info")
    hl_info.Info = MagicMock()
    hl_exc = types.ModuleType("hyperliquid.exchange")
    hl_exc.Exchange = MagicMock()
    hl_utils = types.ModuleType("hyperliquid.utils")
    hl_const = types.ModuleType("hyperliquid.utils.constants")
    hl_const.MAINNET_API_URL = "https://api.hyperliquid.xyz"
    hl_const.TESTNET_API_URL = "https://api.hyperliquid-testnet.xyz"
    sys.modules["hyperliquid"] = hl_pkg
    sys.modules["hyperliquid.info"] = hl_info
    sys.modules["hyperliquid.exchange"] = hl_exc
    sys.modules["hyperliquid.utils"] = hl_utils
    sys.modules["hyperliquid.utils.constants"] = hl_const

os.environ.setdefault("TAAPI_API_KEY", "test-taapi-key")
os.environ.setdefault("OPENROUTER_API_KEY", "test-openrouter-key")
os.environ.setdefault("HYPERLIQUID_PRIVATE_KEY", "0x" + "11" * 32)

from src.trading.hyperliquid_api import HyperliquidAPI


class TestHyperliquidOrderStatusValidation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.info_patcher = patch("src.trading.hyperliquid_api.Info")
        self.exchange_patcher = patch("src.trading.hyperliquid_api.Exchange")
        self.info_patcher.start()
        self.exchange_patcher.start()
        self.api = HyperliquidAPI()
        self.api._meta_cache = [
            {"universe": [{"name": "BTC", "szDecimals": 5}, {"name": "ETH", "szDecimals": 4}]}
        ]

    def tearDown(self):
        self.info_patcher.stop()
        self.exchange_patcher.stop()

    async def test_market_buy_raises_on_http200_embedded_status_error_without_retrying(self):
        rejected = {
            "status": "ok",
            "response": {
                "type": "order",
                "data": {"statuses": [{"error": "Order must have minimum value of $10. asset=0"}]},
            },
        }
        self.api.exchange.market_open = MagicMock(return_value=rejected)

        with self.assertRaisesRegex(RuntimeError, r"Order rejected for BTC: Order must have minimum value of \$10"):
            await self.api.place_buy_order("BTC", 0.00005)
        self.assertEqual(self.api.exchange.market_open.call_count, 1)

    async def test_market_sell_raises_on_insufficient_margin_error(self):
        rejected = {
            "status": "ok",
            "response": {
                "type": "order",
                "data": {"statuses": [{"error": "Insufficient margin to place order. asset=1"}]},
            },
        }
        self.api.exchange.market_open = MagicMock(return_value=rejected)

        with self.assertRaisesRegex(RuntimeError, "Order rejected for ETH: Insufficient margin"):
            await self.api.place_sell_order("ETH", 5.0)
        self.assertEqual(self.api.exchange.market_open.call_count, 1)

    async def test_stop_loss_raises_on_top_level_err_status(self):
        err_resp = {"status": "err", "response": "User or API Wallet does not exist."}
        self.api.exchange.order = MagicMock(return_value=err_resp)

        with self.assertRaisesRegex(RuntimeError, "Order failed for ETH: User or API Wallet does not exist"):
            await self.api.place_stop_loss("ETH", True, 0.1, 2400.0)
        self.assertEqual(self.api.exchange.order.call_count, 1)

    async def test_filled_and_resting_orders_succeed_and_extract_oids(self):
        filled = {
            "status": "ok",
            "response": {
                "type": "order",
                "data": {"statuses": [{"filled": {"oid": 101, "totalSz": "0.01", "avgPx": "95000.0"}}]},
            },
        }
        resting = {
            "status": "ok",
            "response": {"type": "order", "data": {"statuses": [{"resting": {"oid": 102}}]}},
        }
        self.api.exchange.market_open = MagicMock(return_value=filled)
        self.api.exchange.order = MagicMock(return_value=resting)

        buy_res = await self.api.place_buy_order("BTC", 0.010004)
        tp_res = await self.api.place_take_profit("BTC", True, 0.010004, 98000.0)
        self.assertEqual(self.api.extract_oids(buy_res), [101])
        self.assertEqual(self.api.extract_oids(tp_res), [102])


if __name__ == "__main__":
    unittest.main()
